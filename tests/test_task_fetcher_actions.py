#
# SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
from context_chat_backend.types import ActionType, parse_action_items


def _response(actions: dict) -> dict:
	return { 'actions': actions }


def test_parse_action_items_keeps_valid_items():
	response = _response({
		'1254': {
			'id': 1254,
			'type': 'delete_source_ids',
			'payload': { 'sourceIds': ['files__default:42'] },
		},
	})

	items, invalid_ids = parse_action_items(response)

	assert list(items) == [1254]
	assert items[1254].type is ActionType.DELETE_SOURCE_IDS
	assert invalid_ids == []


def test_parse_action_items_skips_legacy_bookmarks_provider():
	'''A delete_provider_id queued with the legacy bare id `bookmarks` is not
	repaired: the content may have been re-imported since it was queued, so
	running the stale delete could remove live data. It is skipped like any
	other invalid row.'''
	response = _response({
		'1254': {
			'id': 1254,
			'type': 'delete_provider_id',
			'payload': { 'providerId': 'bookmarks' },
		},
	})

	items, invalid_ids = parse_action_items(response)

	assert items == {}
	assert invalid_ids == [1254]


def test_parse_action_items_skips_only_the_malformed_row():
	'''A malformed action must not stall the queue: it is skipped while the
	valid actions still go through.'''
	response = _response({
		'1254': {
			'id': 1254,
			'type': 'delete_provider_id',
			'payload': { 'providerId': 'unknownlegacyid' },
		},
		'1996': {
			'id': 1996,
			'type': 'delete_user_id',
			'payload': { 'userId': 'alice' },
		},
	})

	items, invalid_ids = parse_action_items(response)

	assert list(items) == [1996]
	assert invalid_ids == [1254]


def test_parse_action_items_skips_unknown_action_types():
	response = _response({
		'7': { 'id': 7, 'type': 'unknown_future_action', 'payload': {} },
	})

	items, invalid_ids = parse_action_items(response)

	assert items == {}
	assert invalid_ids == [7]


def test_parse_action_items_empty_queue():
	items, invalid_ids = parse_action_items(_response({}))

	assert items == {}
	assert invalid_ids == []
