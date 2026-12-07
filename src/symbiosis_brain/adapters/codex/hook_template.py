"""Pure renderer shared by the manual Codex command and update inspection."""

import json
import re
import shlex
from pathlib import Path


def _checked_path(path: Path) -> str:
    if not path.is_absolute():
        raise ValueError("hook paths must be absolute")
    value = str(path)
    # The supported domain deliberately excludes shell expansion/quoting characters.
    if re.fullmatch(r"[\w .:/\\-]+", value) is None:
        raise ValueError("hook path contains unsupported shell characters")
    return value


def render_hook_template(template: str, executable: Path, vault: Path) -> dict:
    executable_arg, vault_arg = _checked_path(executable), _checked_path(vault)
    posix = f"{shlex.quote(executable_arg)} codex-hook --vault {shlex.quote(vault_arg)}"
    windows = f"& '{executable_arg}' codex-hook --vault '{vault_arg}'"
    result = json.loads(template)
    for groups in result["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                hook["command"] = hook["command"].replace("{{COMMAND}}", posix)
                hook["commandWindows"] = hook["commandWindows"].replace("{{COMMAND_WINDOWS}}", windows)
    return result
