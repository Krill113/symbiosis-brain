"""Private pipe worker. Run with the explicitly configured offline ML interpreter only."""
import hashlib
import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path


def _score(query, passages, encode, predict):
    states = [f'Task: {query}\nPassage: {p}' for p in passages]
    if any(encode(state)['state_tokens_dropped'] for state in states):
        return None
    scores = []
    for result in predict(states):
        p = result['answers']['relevance']['probabilities']
        scores.append(round(p['direct'] + p['indirect'], 4))
    return scores


def main(folder: Path, pipe):
    def offline(event, args):
        if event == 'socket.connect':
            raise PermissionError('offline worker')

    sys.addaudithook(offline)
    with (folder / 'model.safetensors').open('rb') as f:
        model_id = hashlib.file_digest(f, 'sha256').hexdigest()
    questions = json.loads((folder / 'questions.json').read_bytes())['questions']
    if list(questions['relevance']['criteria']) != ['direct', 'indirect', 'topical', 'inapplicable']:
        raise ValueError('incompatible checkpoint')

    import laya
    import torch
    from laya.agent import Agent
    from laya.common import build_sequence

    torch.set_num_threads(min(8, os.cpu_count() or 1))
    torch.set_num_interop_threads(1)
    agent = laya.load(str(folder), device='cpu')
    question = Agent._to_internal(questions['relevance'])

    def encode(state):
        return build_sequence(agent.tok, state, question, max_len=agent.cfg['max_len'],
                              head_max_len=agent.cfg['head_max_len'], return_truncation_stats=True)[-1]

    def predict(states):
        return agent.predict_batch(states, questions, batch_size=5)

    print(model_id, file=pipe, flush=True)
    with torch.inference_mode():
        for line in sys.stdin:
            request = json.loads(line)
            result = _score(request['query'], request['passages'], encode, predict)
            print(json.dumps(result, allow_nan=False), file=pipe, flush=True)


if __name__ == '__main__':
    # Library chatter must not be interpreted as a prediction or reach the MCP stream.
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        main(Path(sys.argv[1]), output)
