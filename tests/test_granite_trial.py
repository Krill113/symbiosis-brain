"""Opt-in registration must not replace the current model or create another index."""
from symbiosis_brain import search


GRANITE = 'ibm-granite/granite-embedding-97m-multilingual-r2-int8'


def test_granite_registered_without_model_load():
    from fastembed import TextEmbedding
    active = search._MODEL_NAME
    search._ensure_custom_model_registered(GRANITE)
    search._ensure_custom_model_registered(GRANITE)
    models = [m for m in TextEmbedding.list_supported_models() if m['model'] == GRANITE]
    assert len(models) == 1
    assert models[0]['model_file'] == 'onnx/model_quint8_avx2.onnx'
    assert models[0]['sources']['hf'] == 'ibm-granite/granite-embedding-97m-multilingual-r2'
    assert TextEmbedding.get_embedding_size(GRANITE) == 384
    assert search._model_prefixes(GRANITE) == ('', '')
    assert search._MODEL_NAME == active


def test_granite_bounds_long_inputs_without_changing_e5(monkeypatch, tmp_path):
    from tokenizers import Tokenizer, models
    from types import SimpleNamespace
    seen = []
    class LocalEmbedding:
        def __init__(self, model_name):
            tokenizer = Tokenizer(models.WordLevel({'x': 0}, unk_token='x'))
            self.model = SimpleNamespace(tokenizer=tokenizer)
        def embed(self, texts, batch_size):
            seen.append((batch_size, self.model.tokenizer.truncation))
            return [[3,4]] * len(texts)
    monkeypatch.setattr('fastembed.TextEmbedding', LocalEmbedding)
    monkeypatch.setattr(search, '_ensure_custom_model_registered', lambda name: None)
    monkeypatch.setattr(search, 'LOCK_DIR', tmp_path)
    for name in (GRANITE, 'intfloat/multilingual-e5-small-int8'):
        monkeypatch.setattr(search, '_MODEL_NAME', name)
        monkeypatch.setattr(search, '_embedder', None)
        assert len(search._embed(['x'])) == 1
    assert seen[0][0] == 1
    assert seen[0][1]['max_length'] == 2048
    assert seen[1] == (16, None)
