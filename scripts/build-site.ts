import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const PYLIB = path.join(ROOT, '.pylib');

function pythonEnv(): NodeJS.ProcessEnv {
  const existing = process.env.PYTHONPATH;
  return {
    ...process.env,
    PYTHONPATH: existing ? `${PYLIB}:${existing}` : PYLIB,
  };
}

function hasJinja2(): boolean {
  try {
    execFileSync('python3', ['-c', 'import jinja2, markupsafe'], {
      cwd: ROOT,
      env: pythonEnv(),
      stdio: 'ignore',
    });
    return true;
  } catch {
    return false;
  }
}

interface PyPiFile {
  filename: string;
  packagetype: string;
  url: string;
}

async function downloadFile(url: string, dest: string): Promise<void> {
  const res = await fetch(url);
  if (!res.ok) {
    throw new Error(`Failed to download ${url}: ${res.status} ${res.statusText}`);
  }
  const buf = Buffer.from(await res.arrayBuffer());
  fs.writeFileSync(dest, buf);
}

async function installWheel(pkg: string, pickUrl: (files: PyPiFile[]) => string): Promise<void> {
  const res = await fetch(`https://pypi.org/pypi/${pkg}/json`);
  if (!res.ok) {
    throw new Error(`Failed to fetch PyPI metadata for ${pkg}: ${res.status}`);
  }
  const meta = (await res.json()) as { urls: PyPiFile[] };
  const url = pickUrl(meta.urls);
  const tmpFile = path.join(os.tmpdir(), `${pkg.toLowerCase()}-${Date.now()}.pkg`);
  await downloadFile(url, tmpFile);
  fs.mkdirSync(PYLIB, { recursive: true });

  if (url.endsWith('.whl')) {
    execFileSync(
      'python3',
      [
        '-c',
        'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])',
        tmpFile,
        PYLIB,
      ],
      { stdio: 'inherit' },
    );
  } else {
    execFileSync(
      'python3',
      [
        '-c',
        `import sys, tarfile, pathlib, shutil, tempfile
with tempfile.TemporaryDirectory() as d:
    with tarfile.open(sys.argv[1]) as tf:
        tf.extractall(d)
    for src in pathlib.Path(d).glob("*/src/*"):
        if src.is_dir():
            dst = pathlib.Path(sys.argv[2]) / src.name
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)`,
        tmpFile,
        PYLIB,
      ],
      { stdio: 'inherit' },
    );
  }

  fs.rmSync(tmpFile, { force: true });
}

export async function buildSite(): Promise<void> {
  if (!hasJinja2()) {
    console.log('Installing Jinja2 and MarkupSafe into .pylib for Python site build...');
    const pyVer = execFileSync(
      'python3',
      ['-c', 'import sys; print(f"cp{sys.version_info.major}{sys.version_info.minor}")'],
      { encoding: 'utf8' },
    ).trim();

    await installWheel('MarkupSafe', (files) => {
      const wheel = files.find(
        (f) =>
          f.packagetype === 'bdist_wheel' &&
          f.filename.includes(`-${pyVer}-`) &&
          f.filename.includes('manylinux') &&
          f.filename.includes('x86_64'),
      );
      if (wheel) return wheel.url;
      const sdist = files.find((f) => f.packagetype === 'sdist');
      if (sdist) return sdist.url;
      throw new Error('Could not find MarkupSafe distribution on PyPI');
    });

    await installWheel('Jinja2', (files) => {
      const wheel = files.find(
        (f) => f.packagetype === 'bdist_wheel' && f.filename.endsWith('py3-none-any.whl'),
      );
      if (wheel) return wheel.url;
      throw new Error('Could not find Jinja2 wheel on PyPI');
    });
  }

  const viteBin = path.join(ROOT, 'node_modules', '.bin', 'vite');
  execFileSync(viteBin, ['build'], {
    cwd: ROOT,
    stdio: 'inherit',
  });

  execFileSync('python3', ['build.py'], {
    cwd: ROOT,
    env: pythonEnv(),
    stdio: 'inherit',
  });
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  buildSite().catch((err) => {
    console.error(err);
    process.exit(1);
  });
}
