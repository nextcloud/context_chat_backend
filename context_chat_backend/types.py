#
# SPDX-FileCopyrightText: 2024 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
import logging
import re
from collections.abc import Mapping
from enum import StrEnum
from io import BytesIO
from typing import Annotated, Any, Literal, Self

import niquests
from pydantic import (
	AfterValidator,
	BaseModel,
	Discriminator,
	TypeAdapter,
	ValidationError,
	computed_field,
	field_validator,
	model_validator,
)

from .mimetype_list import SUPPORTED_MIMETYPES
from .vectordb.types import UpdateAccessOp

__all__ = [
	'DEFAULT_EM_MODEL_ALIAS',
	'EmbeddingException',
	'LoaderException',
	'TConfig',
	'TEmbeddingAuthApiKey',
	'TEmbeddingAuthBasic',
	'TEmbeddingConfig',
]

DEFAULT_EM_MODEL_ALIAS = 'em_model'
FILES_PROVIDER_ID = 'files__default'


def is_valid_source_id(source_id: str) -> bool:
	# note the ":" in the item id part
	return re.match(r'^[a-zA-Z0-9_-]+__[a-zA-Z0-9_-]+: [a-zA-Z0-9:-]+$', source_id) is not None


def is_valid_provider_id(provider_id: str) -> bool:
	return re.match(r'^[a-zA-Z0-9_-]+__[a-zA-Z0-9_-]+$', provider_id) is not None


def _validate_source_ids(source_ids: list[str]) -> list[str]:
	if (
		not isinstance(source_ids, list)
		or not all(isinstance(sid, str) and sid.strip() != '' for sid in source_ids)
		or len(source_ids) == 0
	):
		raise ValueError('sourceIds must be a non-empty list of non-empty strings')
	return [sid.strip() for sid in source_ids]


def _validate_source_id(source_id: str) -> str:
	return _validate_source_ids([source_id])[0]


def _validate_provider_id(provider_id: str) -> str:
	if not isinstance(provider_id, str) or not is_valid_provider_id(provider_id):
		raise ValueError('providerId must be a valid provider ID string')
	return provider_id


def _validate_user_ids(user_ids: list[str]) -> list[str]:
	if (
		not isinstance(user_ids, list)
		or not all(isinstance(uid, str) and uid.strip() != '' for uid in user_ids)
		or len(user_ids) == 0
	):
		raise ValueError('userIds must be a non-empty list of non-empty strings')
	return [uid.strip() for uid in user_ids]


def _validate_user_id(user_id: str) -> str:
	return _validate_user_ids([user_id])[0]


def _get_file_id_from_source_ref(source_ref: str) -> int:
	'''
	source reference is in the format "FILES_PROVIDER_ID: <file_id>".
	'''
	if not source_ref.startswith(f'{FILES_PROVIDER_ID}: '):
		raise ValueError(f'Source reference does not start with expected prefix: {source_ref}')

	try:
		return int(source_ref[len(f'{FILES_PROVIDER_ID}: '):])
	except ValueError as e:
		raise ValueError(
			f'Invalid source reference format for extracting file_id: {source_ref}'
		) from e


class TEmbeddingAuthApiKey(BaseModel):
	apikey: str

class TEmbeddingAuthBasic(BaseModel):
	username: str
	password: str

class TEmbeddingConfig(BaseModel):
	base_url: str = 'http://localhost:5000/v1'
	workers: int = 1
	connect_timeout: int = 15
	request_timeout: int = 1750
	model_name: str | None = DEFAULT_EM_MODEL_ALIAS
	auth: TEmbeddingAuthApiKey | TEmbeddingAuthBasic | None = None
	remote_service: bool = False
	batch_size: int = 100  # max texts per embedding API request, 0 = no batching
	llama: dict = dict()  # noqa: C408


class TConfig(BaseModel):
	debug: bool = False
	uvicorn_log_level: str = 'info'
	disable_aaa: bool = False
	verify_ssl: bool = True
	use_colors: bool = True
	uvicorn_workers: int = 1
	embedding_chunk_size: int = 2000
	doc_indexing_batch_size: int = 32
	actions_batch_size: int = 512
	file_parsing_cpu_count: int = -1
	concurrent_file_fetches: int = 10

	vectordb: tuple[str, dict]
	embedding: TEmbeddingConfig
	llm: tuple[str, dict]


class LoaderException(Exception):
	...


class EmbeddingException(Exception):
	def __init__(self, msg: str, response: niquests.Response | None = None):
		super().__init__(msg)
		self.response = response

class RetryableEmbeddingException(EmbeddingException):
	"""
	Exception that indicates that the embedding request can be retried.

	This keeps the indexing loop running and adds to the retry list.
	The parent exception would break the loop and stop the indexing process.
	"""

class FatalEmbeddingException(EmbeddingException):
	"""
	Exception that indicates a fatal error in the embedding request.

	Either malformed request, authentication error, or other non-retryable error.
	"""

class DocErrorEmbeddingException(EmbeddingException):
	"""
	Exception that indicates a fatal error for the document, this document should not be retried.
	"""


class AppRole(StrEnum):
	NORMAL = 'normal'
	INDEXING = 'indexing'
	REQUEST_PROC = 'requestproc'
	UPDATES_PROC = 'updatesproc'


class CommonSourceItem(BaseModel):
	userIds: Annotated[list[str], AfterValidator(_validate_user_ids)]
	# source_id of the form "appId__providerId: itemId"
	reference: Annotated[str, AfterValidator(_validate_source_id)]
	title: str
	modified: int
	type: str
	provider: Annotated[str, AfterValidator(_validate_provider_id)]
	size: float

	@field_validator('modified', mode='before')
	@classmethod
	def validate_modified(cls, v):
		if isinstance(v, int):
			return v
		if isinstance(v, str):
			try:
				return int(v)
			except ValueError as e:
				raise ValueError(f'Invalid modified value: {v}') from e
		raise ValueError(f'Invalid modified type: {type(v)}')

	@field_validator('reference', 'title', 'type', 'provider')
	@classmethod
	def validate_strings_non_empty(cls, v):
		if not isinstance(v, str) or v.strip() == '':
			raise ValueError('Must be a non-empty string')
		return v.strip()

	@field_validator('size')
	@classmethod
	def validate_size(cls, v):
		if isinstance(v, int | float) and v >= 0:
			return float(v)
		raise ValueError(f'Invalid size value: {v}, must be a non-negative number')

	@model_validator(mode='after')
	def validate_type(self) -> Self:
		if self.reference.startswith(FILES_PROVIDER_ID) and self.type not in SUPPORTED_MIMETYPES:
			raise ValueError(f'Unsupported file type: {self.type} for reference {self.reference}')
		return self


class ReceivedFileItem(CommonSourceItem):
	content: None

	@computed_field
	@property
	def file_id(self) -> int:
		return _get_file_id_from_source_ref(self.reference)


class SourceItem(CommonSourceItem):
	'''
	Used for the unified queue of items to process, after fetching the content for files
	and for directly fetched content providers.
	'''
	content: str | BytesIO

	@field_validator('content')
	@classmethod
	def validate_content(cls, v):
		if isinstance(v, str):
			if v.strip() == '':
				raise ValueError('Content must be a non-empty string')
			return v.strip()
		if isinstance(v, BytesIO):
			if v.getbuffer().nbytes == 0:
				raise ValueError('Content must be a non-empty BytesIO')
			return v
		raise ValueError('Content must be either a non-empty string or a non-empty BytesIO')

	class Config:
		# to allow BytesIO in content field
		arbitrary_types_allowed = True


class ItemValidationError(BaseModel):
	'''Wraps a per-item Pydantic validation failure so the rest of the batch can still be processed.'''
	error: str
	raw: Any


class FilesQueueItems(BaseModel):
	files: Mapping[int, ReceivedFileItem | ItemValidationError]  # db id as the key
	content_providers: Mapping[int, SourceItem | ItemValidationError]  # db id as the key

	# so the FilesQueueItems validation does not fail altogether only for one item being invalid
	@model_validator(mode='before')
	@classmethod
	def validate_items_individually(cls, data: Any) -> Any:
		if not isinstance(data, dict):
			return data
		for collection_key, item_cls in (
			('files', ReceivedFileItem),
			('content_providers', SourceItem),
		):
			if not isinstance(data.get(collection_key), dict):
				continue
			result: dict = {}
			for k, v in data[collection_key].items():
				try:
					item_cls.model_validate(v)
					result[k] = v
				except (ValidationError, ValueError) as e:
					result[k] = {'error': str(e), 'raw': v}
			data[collection_key] = result
		return data


class IndexingException(Exception):
	retryable: bool = False

	def __init__(self, message: str, retryable: bool = False):
		super().__init__(message)
		self.retryable = retryable


class IndexingError(BaseModel):
	error: str
	retryable: bool = False


# PHP equivalent for reference:

# class ActionType {
# 	// { sourceIds: array<string> }
# 	public const DELETE_SOURCE_IDS = 'delete_source_ids';
# 	// { providerId: string }
# 	public const DELETE_PROVIDER_ID = 'delete_provider_id';
# 	// { userId: string }
# 	public const DELETE_USER_ID = 'delete_user_id';
# 	// { op: string, userIds: array<string>, sourceId: string }
# 	public const UPDATE_ACCESS_SOURCE_ID = 'update_access_source_id';
# 	// { op: string, userIds: array<string>, providerId: string }
# 	public const UPDATE_ACCESS_PROVIDER_ID = 'update_access_provider_id';
# 	// { userIds: array<string>, sourceId: string }
# 	public const UPDATE_ACCESS_DECL_SOURCE_ID = 'update_access_decl_source_id';
# }


class ActionPayloadDeleteSourceIds(BaseModel):
	sourceIds: Annotated[list[str], AfterValidator(_validate_source_ids)]


class ActionPayloadDeleteProviderId(BaseModel):
	providerId: Annotated[str, AfterValidator(_validate_provider_id)]


class DeleteProviderRequest(BaseModel):
	providerKey: Annotated[str, AfterValidator(_validate_provider_id)]


class ActionPayloadDeleteUserId(BaseModel):
	userId: Annotated[str, AfterValidator(_validate_user_id)]


class ActionPayloadUpdateAccessSourceId(BaseModel):
	op: UpdateAccessOp
	userIds: Annotated[list[str], AfterValidator(_validate_user_ids)]
	sourceId: Annotated[str, AfterValidator(_validate_source_id)]


class ActionPayloadUpdateAccessProviderId(BaseModel):
	op: UpdateAccessOp
	userIds: Annotated[list[str], AfterValidator(_validate_user_ids)]
	providerId: Annotated[str, AfterValidator(_validate_provider_id)]


class ActionPayloadUpdateAccessDeclSourceId(BaseModel):
	userIds: Annotated[list[str], AfterValidator(_validate_user_ids)]
	sourceId: Annotated[str, AfterValidator(_validate_source_id)]


class ActionType(StrEnum):
	DELETE_SOURCE_IDS = 'delete_source_ids'
	DELETE_PROVIDER_ID = 'delete_provider_id'
	DELETE_USER_ID = 'delete_user_id'
	UPDATE_ACCESS_SOURCE_ID = 'update_access_source_id'
	UPDATE_ACCESS_PROVIDER_ID = 'update_access_provider_id'
	UPDATE_ACCESS_DECL_SOURCE_ID = 'update_access_decl_source_id'


class CommonActionsQueueItem(BaseModel):
	id: int


class ActionsQueueItemDeleteSourceIds(CommonActionsQueueItem):
	type: Literal[ActionType.DELETE_SOURCE_IDS]
	payload: ActionPayloadDeleteSourceIds


class ActionsQueueItemDeleteProviderId(CommonActionsQueueItem):
	type: Literal[ActionType.DELETE_PROVIDER_ID]
	payload: ActionPayloadDeleteProviderId


class ActionsQueueItemDeleteUserId(CommonActionsQueueItem):
	type: Literal[ActionType.DELETE_USER_ID]
	payload: ActionPayloadDeleteUserId


class ActionsQueueItemUpdateAccessSourceId(CommonActionsQueueItem):
	type: Literal[ActionType.UPDATE_ACCESS_SOURCE_ID]
	payload: ActionPayloadUpdateAccessSourceId


class ActionsQueueItemUpdateAccessProviderId(CommonActionsQueueItem):
	type: Literal[ActionType.UPDATE_ACCESS_PROVIDER_ID]
	payload: ActionPayloadUpdateAccessProviderId


class ActionsQueueItemUpdateAccessDeclSourceId(CommonActionsQueueItem):
	type: Literal[ActionType.UPDATE_ACCESS_DECL_SOURCE_ID]
	payload: ActionPayloadUpdateAccessDeclSourceId


ActionsQueueItem = Annotated[
	ActionsQueueItemDeleteSourceIds
	| ActionsQueueItemDeleteProviderId
	| ActionsQueueItemDeleteUserId
	| ActionsQueueItemUpdateAccessSourceId
	| ActionsQueueItemUpdateAccessProviderId
	| ActionsQueueItemUpdateAccessDeclSourceId,
	Discriminator('type'),
]


class ActionsQueueItems(BaseModel):
	actions: Mapping[int, ActionsQueueItem]


_ACTION_ITEM_ADAPTER = TypeAdapter(ActionsQueueItem)
_logger = logging.getLogger('ccb.types')

# Bare provider ids queued before the PHP side started writing full
# appId__providerId keys. Only ids verified against the provider's own
# registration belong here — never guess a mapping for an unknown id.
LEGACY_PROVIDER_ID_REPAIRS = {
	'bookmarks': 'bookmarks__bookmarks',
}


def _repair_legacy_provider_id(raw_item: Any) -> bool:
	if not isinstance(raw_item, dict):
		return False
	if raw_item.get('type') != ActionType.DELETE_PROVIDER_ID:
		return False
	payload = raw_item.get('payload')
	if not isinstance(payload, dict):
		return False
	repaired = LEGACY_PROVIDER_ID_REPAIRS.get(payload.get('providerId'))
	if repaired is None:
		return False
	payload['providerId'] = repaired
	return True


def parse_action_items(response: Any) -> tuple[dict[int, ActionsQueueItem], list[int]]:
	'''
	Validates each queued action individually instead of the whole batch at
	once: a single malformed row must not stall the queue. Legacy-format rows
	that can be verified are repaired in place; the rest are skipped and left
	in the queue for remediation — the caller must not acknowledge them, since
	their cleanup request still stands.
	'''
	items: dict[int, ActionsQueueItem] = {}
	invalid_ids: list[int] = []
	for db_id, raw_item in (response.get('actions') or {}).items():
		try:
			items[int(db_id)] = _ACTION_ITEM_ADAPTER.validate_python(raw_item)
		except (ValidationError, ValueError):
			if _repair_legacy_provider_id(raw_item):
				try:
					items[int(db_id)] = _ACTION_ITEM_ADAPTER.validate_python(raw_item)
					_logger.info('Repaired legacy delete_provider_id payload', extra={ 'db_id': db_id })
					continue
				except (ValidationError, ValueError):
					pass
			_logger.warning(
				'Skipping invalid actions queue item; leaving in queue for remediation',
				extra={ 'db_id': db_id },
			)
			invalid_ids.append(int(db_id))
	return items, invalid_ids
