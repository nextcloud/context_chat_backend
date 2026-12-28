# SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
"""Unit tests for orphaned embedding chunks in VectorDB.add_indocuments().

The vector store client commits embedding rows in its own session before the
documents store row that references them is written. Every exit path that does
not reach a committed docs row must drop those chunks.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import psycopg
import sqlalchemy as sa
from langchain_core.documents import Document
from langchain_postgres.vectorstores import _get_embedding_collection_store

from context_chat_backend.chain.types import InDocument
from context_chat_backend.types import DocErrorEmbeddingException
from context_chat_backend.vectordb.pgvector import VectorDB

EmbeddingStore, _ = _get_embedding_collection_store(1024)


def _make_vectordb() -> tuple[VectorDB, MagicMock, MagicMock]:
	vectordb = VectorDB.__new__(VectorDB)
	vectordb.client = MagicMock()
	vectordb.client.EmbeddingStore = EmbeddingStore
	vectordb.client.get_collection.return_value = SimpleNamespace(uuid='collection-uuid')
	session = MagicMock()
	session.__enter__.return_value = session
	vectordb.session_maker = MagicMock(return_value=session)
	return vectordb, session, vectordb.client


def _indoc(source_id: str, chunks: int) -> InDocument:
	return InDocument(
		documents=[Document(page_content=f'chunk {i}') for i in range(chunks)],
		userIds=['user1'],
		source_id=source_id,
		provider='files',
		modified=1,
	)


def _unique_violation() -> sa.exc.IntegrityError:
	return sa.exc.IntegrityError('INSERT INTO docs', {}, psycopg.errors.UniqueViolation('duplicate key'))


def _drop_calls(drop_mock: MagicMock) -> list[list[str]]:
	return [call.args[1] for call in drop_mock.call_args_list]


def test_committed_document_drops_nothing():
	vectordb, _session, client = _make_vectordb()
	client.add_documents.return_value = ['chunk-1', 'chunk-2']
	drop_mock = MagicMock(wraps=vectordb._drop_orphaned_chunks)
	vectordb._drop_orphaned_chunks = drop_mock  # pyright: ignore[reportAttributeAccessIssue]

	results = vectordb.add_indocuments({1: _indoc('files:1', 2)})

	assert results[1] is None
	assert all(ids == [] for ids in _drop_calls(drop_mock))


def test_unique_violation_drops_the_new_chunks():
	vectordb, session, client = _make_vectordb()
	client.add_documents.return_value = ['chunk-1', 'chunk-2']
	session.commit.side_effect = [_unique_violation(), None, None, None]
	drop_mock = MagicMock(wraps=vectordb._drop_orphaned_chunks)
	vectordb._drop_orphaned_chunks = drop_mock  # pyright: ignore[reportAttributeAccessIssue]

	results = vectordb.add_indocuments({1: _indoc('files:1', 2)})

	assert results[1] is None
	# once in the UniqueViolation handler, once at the top of orphan cleanup
	assert session.rollback.call_count == 2
	assert ['chunk-1', 'chunk-2'] in _drop_calls(drop_mock)


def test_failed_batch_drops_the_written_chunks(monkeypatch):
	monkeypatch.setattr('context_chat_backend.vectordb.pgvector.PG_BATCH_SIZE', 10)
	vectordb, _session, client = _make_vectordb()
	client.add_documents.side_effect = [
		['chunk-1', 'chunk-2'],
		DocErrorEmbeddingException('corrupt document'),
	]
	drop_mock = MagicMock(wraps=vectordb._drop_orphaned_chunks)
	vectordb._drop_orphaned_chunks = drop_mock  # pyright: ignore[reportAttributeAccessIssue]

	results = vectordb.add_indocuments({1: _indoc('files:1', 4)})

	assert results[1] is not None
	assert results[1].retryable is False
	assert ['chunk-1', 'chunk-2'] in _drop_calls(drop_mock)


def test_drop_orphaned_chunks_deletes_and_commits():
	vectordb, session, _client = _make_vectordb()

	vectordb._drop_orphaned_chunks('files:test', ['chunk-1', 'chunk-2'])

	delete_calls = [c.args[0] for c in session.execute.call_args_list]
	assert len(delete_calls) == 1
	assert isinstance(delete_calls[0], sa.sql.dml.Delete)
	session.commit.assert_called_once()


def test_drop_orphaned_chunks_recovers_a_failed_session():
	'''The session maker is thread-scoped: a failed commit leaves the shared
	session unusable until it is rolled back.'''
	vectordb, session, _client = _make_vectordb()

	vectordb._drop_orphaned_chunks('files:test', ['chunk-1'])

	session.rollback.assert_called_once()


def test_drop_orphaned_chunks_batches_large_id_lists(monkeypatch):
	'''The delete must stay under the 65535 bind-parameter limit.'''
	monkeypatch.setattr('context_chat_backend.vectordb.pgvector.PG_BATCH_SIZE', 2)
	vectordb, session, _client = _make_vectordb()

	vectordb._drop_orphaned_chunks('files:test', ['c1', 'c2', 'c3', 'c4', 'c5'])

	delete_calls = [c.args[0] for c in session.execute.call_args_list]
	assert len(delete_calls) == 3


def test_drop_orphaned_chunks_keeps_ids_still_referenced_by_documents():
	'''If the document commit succeeded server-side while its response was
	lost, the chunks are still referenced and must not be deleted.'''
	vectordb, session, _client = _make_vectordb()

	vectordb._drop_orphaned_chunks('files:test', ['chunk-1'])

	delete_stmt = session.execute.call_args_list[0].args[0]
	sql = str(delete_stmt.compile(compile_kwargs={'literal_binds': False}))
	assert 'NOT IN' in sql.upper()
	assert 'UNNEST' in sql.upper()
	# the reference lookup must be bounded to this source's document row,
	# not expanded over the whole index
	assert 'source_id' in sql


def test_drop_orphaned_chunks_noop_on_empty_list():
	vectordb, session, _client = _make_vectordb()

	vectordb._drop_orphaned_chunks('files:test', [])

	session.execute.assert_not_called()
