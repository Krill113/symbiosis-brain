"""The existing Codex supervisor must not lose a committed prompt response."""
import subprocess
import sys
import time

from symbiosis_brain.adapters.codex import supervisor


def test_prompt_transport_keeps_committed_baseline_when_worker_stalls():
    child = subprocess.Popen(
        [sys.executable, '-I', '-c',
         'import sys,time; sys.stdin.buffer.read(); '
         'print(\'B:{"continue":true,"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":"local"}}\',flush=True); '
         'time.sleep(10)'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    try:
        response, completed = supervisor._communicate_prompt(child, b'{}', time.monotonic() + 1)
        assert not completed
        assert response['hookSpecificOutput']['additionalContext'] == 'local'
    finally:
        child.kill()
        child.communicate(timeout=5)


def test_parent_accepts_complete_suffix_after_previous_short_watchdog():
    baseline = ('{"continue":true,"hookSpecificOutput":{"hookEventName":"UserPromptSubmit",'
                '"additionalContext":"local"}}')
    final = baseline.replace('"local"', '"local\\n\\nforeign"')
    child = subprocess.Popen(
        [sys.executable, '-I', '-c',
         'import sys,time; sys.stdin.buffer.read(); print(sys.argv[1],flush=True); '
         'time.sleep(.17); print(sys.argv[2],flush=True)', 'B:' + baseline, final],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    try:
        response, _ = supervisor._communicate_prompt(child, b'{}', time.monotonic() + 3)
        assert response['hookSpecificOutput']['additionalContext'] == 'local\n\nforeign'
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=5)
