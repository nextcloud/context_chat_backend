#
# SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
'''Tests that add_indocuments() never leaves chunks without a docs row.

Needs the runtime dependencies and a pgvector Postgres given in CCB_DB_URL,
so it is skipped in the unit test job, which only installs pytest.
'''

import multiprocessing as mp
import os
import signal

import pytest

pytest.importorskip('sqlalchemy')
pytest.importorskip('langchain_postgres')

import sqlalchemy as sa
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

from context_chat_backend.chain.types import InDocument
from context_chat_backend.types import RetryableEmbeddingException
from context_chat_backend.vectordb import pgvector
from context_chat_backend.vectordb.pgvector import VectorDB

pytestmark = pytest.mark.skipif(not os.getenv('CCB_DB_URL'), reason='CCB_DB_URL not set')


class FakeEmbeddings(Embeddings):
	def embed_documents(self, texts: list[str]) -> list[list[float]]:
		return [[float(len(t) % 7), 0.5, 0.25, 1.0] for t in texts]

	def embed_query(self, text: str) -> list[float]:
		return [1.0, 0.5, 0.25, 1.0]


def indoc(source_id: str, n: int, user_ids: list[str] | None = None) -> InDocument:
	return InDocument(
		documents=[Document(page_content=f'{source_id} chunk {i}', metadata={'source': source_id}) for i in range(n)],
		userIds=user_ids or ['alice'],
		source_id=source_id,
		provider='files',
		modified=1700000000,
	)


def counts(db: VectorDB) -> tuple[int, int]:
	with db.session_maker() as session:
		total = session.execute(sa.text('SELECT count(*) FROM langchain_pg_embedding')).scalar()
		orphans = session.execute(sa.text(
			'SELECT count(*) FROM langchain_pg_embedding e WHERE NOT EXISTS '
			'(SELECT 1 FROM docs d WHERE e.id::uuid = ANY(d.chunks))'
		)).scalar()
	return int(total or 0), int(orphans or 0)


def access(db: VectorDB, source_id: str) -> list[str]:
	with db.session_maker() as session:
		return sorted(session.execute(
			sa.text('SELECT uid FROM access_list WHERE source_id = :s'), {'s': source_id}
		).scalars())


@pytest.fixture
def db():
	db = VectorDB(FakeEmbeddings(), connection=os.environ['CCB_DB_URL'])
	with db.session_maker() as session:
		session.execute(sa.text('TRUNCATE access_list, docs'))
		session.execute(sa.text('DELETE FROM langchain_pg_embedding'))
		session.commit()
	return db


def test_add_stores_chunks_and_docs(db):
	assert db.add_indocuments({1: indoc('files:1', 3)}) == {1: None}
	assert counts(db) == (3, 0)
	assert access(db, 'files:1') == ['alice']


def test_duplicate_source_leaves_no_orphans(db):
	db.add_indocuments({1: indoc('files:1', 3)})
	assert db.add_indocuments({1: indoc('files:1', 3, ['bob'])}) == {1: None}
	assert counts(db) == (3, 0)
	assert access(db, 'files:1') == ['bob']

	db.delete_source_ids(['files:1'])
	assert counts(db) == (0, 0)


def test_failure_after_chunks_written_leaves_no_orphans(db, monkeypatch):
	def fail(*args, **kwargs):
		raise RuntimeError('simulated failure')

	monkeypatch.setattr(db, 'decl_update_access', fail)
	results = db.add_indocuments({1: indoc('files:1', 2), 2: indoc('files:2', 2)})
	assert all(isinstance(r, pgvector.IndexingError) and r.retryable for r in results.values())
	# the docs row is committed before the access update, so its chunks are referenced
	assert counts(db)[1] == 0

	monkeypatch.undo()
	assert db.add_indocuments({1: indoc('files:1', 2), 2: indoc('files:2', 2)}) == {1: None, 2: None}
	assert counts(db) == (4, 0)


def test_docs_insert_failure_leaves_no_orphans(db, monkeypatch):
	real_add_chunks = db._add_chunks

	def add_chunks_then_break_docs(documents, session):
		ids = real_add_chunks(documents, session)
		session.execute(sa.text('ALTER TABLE docs ADD CONSTRAINT cc_test_fail CHECK (false) NOT VALID'))
		return ids

	monkeypatch.setattr(db, '_add_chunks', add_chunks_then_break_docs)
	try:
		results = db.add_indocuments({1: indoc('files:1', 3)})
	finally:
		with db.session_maker() as session:
			session.rollback()
			session.execute(sa.text('ALTER TABLE docs DROP CONSTRAINT IF EXISTS cc_test_fail'))
			session.commit()

	assert isinstance(results[1], pgvector.IndexingError)
	assert counts(db) == (0, 0)


def test_embedding_failure_in_later_batch_leaves_no_orphans(db, monkeypatch):
	monkeypatch.setattr(pgvector, 'PG_BATCH_SIZE', 10)  # two chunks per batch
	real_embed = db.client.embeddings.embed_documents
	calls = {'n': 0}

	def flaky(texts):
		calls['n'] += 1
		if calls['n'] == 2:
			raise RetryableEmbeddingException('simulated embedding failure')
		return real_embed(texts)

	monkeypatch.setattr(db.client.embeddings, 'embed_documents', flaky)
	results = db.add_indocuments({1: indoc('files:1', 5), 2: indoc('files:2', 1)})
	assert isinstance(results[1], pgvector.IndexingError)
	assert results[2] is None
	assert counts(db) == (1, 0)


def _index_then_die(db_url: str) -> None:
	db = VectorDB(FakeEmbeddings(), connection=db_url)
	orig = db._add_chunks

	def kill(documents, session):
		ids = orig(documents, session)
		os.kill(os.getpid(), signal.SIGKILL)
		return ids

	db._add_chunks = kill
	db.add_indocuments({2: indoc('files:2', 4)})


def test_killed_process_leaves_no_orphans(db):
	db.add_indocuments({1: indoc('files:1', 3)})
	proc = mp.get_context('spawn').Process(target=_index_then_die, args=(os.environ['CCB_DB_URL'],))
	proc.start()
	proc.join(60)
	assert proc.exitcode == -signal.SIGKILL

	assert counts(db) == (3, 0)
	assert db.add_indocuments({2: indoc('files:2', 4)}) == {2: None}
	assert counts(db) == (7, 0)
