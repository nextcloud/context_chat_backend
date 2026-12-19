#
# SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
#
import pytest

from context_chat_backend.model_downloads import get_models_to_fetch


def test_remote_embeddings_only_need_the_tokenizer(monkeypatch, tmp_path):
	monkeypatch.delenv('CC_DOWNLOAD_MODELS_FROM_HF', raising=False)
	models = get_models_to_fetch(str(tmp_path), remote_service=True)

	assert set(models) == {'gpt2'}
	assert models['gpt2']['cache_dir'] == str(tmp_path / 'hub')
	assert set(models['gpt2']['allow_patterns']) == {
		'config.json', 'merges.txt', 'tokenizer.json', 'tokenizer_config.json', 'vocab.json',
	}
	assert models['gpt2']['revision'] == '607a30d783dfa663caf39e06633721c8d4cfcd7e'


@pytest.mark.parametrize('flag', [None, '1', 'True', 'YES'])
def test_local_embeddings_include_the_gguf(monkeypatch, tmp_path, flag):
	if flag is None:
		monkeypatch.delenv('CC_DOWNLOAD_MODELS_FROM_HF', raising=False)
	else:
		monkeypatch.setenv('CC_DOWNLOAD_MODELS_FROM_HF', flag)
	models = get_models_to_fetch(str(tmp_path), remote_service=False)

	filename = 'multilingual-e5-large-instruct-q6_k.gguf'
	url = (
		'https://huggingface.co/Ralriki/multilingual-e5-large-instruct-GGUF/'
		f'resolve/8738f8d3d8f311808479ecd5756607e24c6ca811/{filename}'
	)
	assert set(models) == {url, 'gpt2'}
	assert models[url]['save_path'] == str(tmp_path / filename)


@pytest.mark.parametrize('remote_service', [True, False])
def test_downloads_disabled(monkeypatch, tmp_path, remote_service):
	monkeypatch.setenv('CC_DOWNLOAD_MODELS_FROM_HF', 'false')
	assert get_models_to_fetch(str(tmp_path), remote_service=remote_service) == {}
