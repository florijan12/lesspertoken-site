"""Reproduce the LessPerToken LangChain Classic embedding audit (Python 3.14).

In a fresh virtual environment:
python -m pip install langchain-classic==1.1.0 langchain-core==1.9.8 langchain-openai==1.8.11 langchain-text-splitters==1.2.0 tiktoken==0.14.0 openai==3.76.1
git clone --filter=blob:none --no-checkout https://github.com/langchain-ai/langchain.git lc
python langchain-cache-audit.py lc

Reads tracked files at the specified commit without executing them. The tokenizer
may download its vocabulary on first use. No inference, no API key, no billing.
The recorder returns local IDs for position checks, NOT model vectors.
"""
import asyncio
import json
import subprocess
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

from langchain_classic.embeddings import CacheBackedEmbeddings
from langchain_core.embeddings import Embeddings
from langchain_core.stores import InMemoryByteStore
from langchain_openai import OpenAIEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

SHA = '637122efe78a78436d97839227bbd2100c26db33'
ROOT = 'libs/langchain/langchain_classic'


def corpus(repo):
    def git(*args, data=None):
        return subprocess.run(['git', '-C', str(repo), *args], input=data,
                              stdout=subprocess.PIPE, check=True).stdout
    names = sorted(p for p in git('ls-tree', '-r', '--name-only', SHA, ROOT).decode().splitlines() if p.endswith('.py'))
    specs = ''.join(f'{SHA}:{name}\n' for name in names).encode()
    from io import BytesIO
    stream = BytesIO(git('cat-file', '--batch', data=specs))
    for name in names:
        header = stream.readline().split()
        if len(header) != 3 or header[1] != b'blob':
            raise ValueError(f'Cannot read {name}')
        yield stream.read(int(header[2])).decode('utf-8')
        assert stream.read(1) == b'\n'


class Recorder(Embeddings):
    def __init__(self):
        self.ids, self.forwarded, self.queries = {}, [], []

    def embed_documents(self, texts):
        self.forwarded.extend(texts)
        return [[float(self.ids.setdefault(s, len(self.ids)))] for s in texts]

    def embed_query(self, text):
        self.queries.append(text)
        return [-1.0]


def make_cache(batch_size=None, queries=False):
    rec = Recorder()
    cache = CacheBackedEmbeddings.from_bytes_store(
        rec, InMemoryByteStore(), batch_size=batch_size, key_encoder='sha256',
        query_embedding_cache=InMemoryByteStore() if queries else False)
    return rec, cache


def embed_once(cache, texts):
    if not texts:
        return []
    unique = list(dict.fromkeys(texts))
    vectors = cache.embed_documents(unique)
    lookup = dict(zip(unique, vectors, strict=True))
    return [lookup[text].copy() for text in texts]


async def controls():
    sample = ['A', 'B', 'A']
    rec, cache = make_cache(batch_size=1)
    assert await cache.aembed_documents(sample) == [[0.0], [1.0], [0.0]]
    assert rec.forwarded == sample
    await cache.aembed_documents(sample)
    assert rec.forwarded == sample
    rec, cache = make_cache()
    cache.embed_documents(['A'])
    rec.forwarded.clear()
    cache.embed_documents(['A', 'B', 'B', 'A'])
    assert rec.forwarded == ['B', 'B']
    assert embed_once(cache, []) == []
    for enabled in (False, True):
        rec, cache = make_cache(queries=enabled)
        for _ in range(3):
            cache.embed_query('Where is the API reference?')
        assert len(rec.queries) == (1 if enabled else 3)
    return {'async_batch_1': 'A,B,A', 'preloaded_A': 'B,B', 'query_calls_default_vs_separate_store': [3, 1]}


def main(repo):
    files = list(corpus(repo))
    # Only use the local tokenization stage, never client.create().
    model = OpenAIEmbeddings(model='text-embedding-3-small', api_key='offline',
                             base_url='http://127.0.0.1:1/v1')
    def count(texts):
        if not texts:
            return 0
        _, _, indices, counts = model._tokenize(texts, model.chunk_size)
        assert indices == list(range(len(texts)))  # No empty or overlong chunks.
        return sum(counts)

    report = {'commit': SHA, 'files': len(files), 'controls': asyncio.run(controls())}
    for size in (0, 500, 1000, 2000):
        splitter = RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=0) if size else None
        groups = [splitter.split_text(f) if splitter else [p for p in f.split('\n\n') if p.strip()] for f in files]
        texts = [t for group in groups for t in group]
        rows = {}
        expected = None
        for mode in ('cold', 'deduplicated', 'batch_size_32', 'per_file'):
            rec, cache = make_cache(32 if mode == 'batch_size_32' else None)
            if mode == 'per_file':
                result = [v for group in groups if group for v in cache.embed_documents(group)]
            else:
                result = embed_once(cache, texts) if mode == 'deduplicated' else cache.embed_documents(texts)
            if expected is None:
                expected = result
            assert expected == result and len(result) == len(texts)
            rows[mode] = [len(rec.forwarded), count(rec.forwarded)]
            rec.forwarded.clear()
            assert cache.embed_documents(texts) == result and not rec.forwarded
        assert rows['cold'] == rows['batch_size_32']
        assert rows['deduplicated'][0] == len(set(texts))
        before, after = rows['cold'][1], rows['deduplicated'][1]
        rows['warm'] = [0, 0]
        rows['saved_tokens'] = before - after
        rows['saved_pct'] = round(100 * (before - after) / before, 3)
        rows['saved_usd_small_large'] = [str((before - after) * Decimal(rate) / 1000000) for rate in ('0.02', '0.13')]
        rows['most_common_count'] = Counter(texts).most_common(1)[0][1]
        report[str(size or 'blank_lines')] = rows
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit('Usage: python langchain-cache-audit.py lc (without -O)')
    main(Path(sys.argv[1]))
