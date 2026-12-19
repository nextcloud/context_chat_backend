#
# SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
import os

_EMBEDDING_FILE = 'multilingual-e5-large-instruct-q6_k.gguf'
_EMBEDDING_URL = (
	'https://huggingface.co/Ralriki/multilingual-e5-large-instruct-GGUF/'
	f'resolve/8738f8d3d8f311808479ecd5756607e24c6ca811/{_EMBEDDING_FILE}'
)


def get_models_to_fetch(model_dir: str, *, remote_service: bool) -> dict[str, dict]:
	if os.getenv('CC_DOWNLOAD_MODELS_FROM_HF', 'true').lower() not in ('1', 'true', 'yes'):
		return {}

	models: dict[str, dict] = {}
	if not remote_service:
		models[_EMBEDDING_URL] = {'save_path': os.path.join(model_dir, _EMBEDDING_FILE)}

	# Query token counts are estimated locally even when embeddings are remote.
	models['gpt2'] = {
		'cache_dir': os.path.join(model_dir, 'hub'),
		'allow_patterns': ['config.json', 'merges.txt', 'tokenizer.json', 'tokenizer_config.json', 'vocab.json'],
		'revision': '607a30d783dfa663caf39e06633721c8d4cfcd7e',
	}
	return models
