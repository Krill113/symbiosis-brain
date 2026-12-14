import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.tags import Tag

from symbiosis_brain.update import release_status as rs


def test_prompt_has_only_target_and_tagged_guide(tmp_path):
    from symbiosis_brain.update.tray_state import presentation

    status = rs.ReleaseStatus('0.7.5', None, '0.7.6', None, 'available',
        'https://github.com/Krill113/symbiosis-brain/blob/v0.7.6/docs/updating-brain.md',
        'https://github.com/Krill113/symbiosis-brain/releases/tag/v0.7.6')
    view = presentation(status)
    assert view['prompt'].startswith('Run `symbiosis-brain update`')
    assert '0.7.6' in view['prompt'] and 'stop' in view['prompt']
    assert 'https://' not in view['prompt']
    assert view['release_url'] == status.release_url
    assert 'vault' not in json.dumps(view)
    assert presentation(rs.ReleaseStatus('0.7.5', None, '0.7.6', None, 'stale'))['prompt'] is None


def test_balloon_origin_and_dedup_across_runtimes(tmp_path, monkeypatch):
    from symbiosis_brain.update import tray_state as tray

    monkeypatch.setenv('SYMBIOSIS_BRAIN_UPDATE_CHECK', 'on')
    monkeypatch.setattr(rs, '_directory', lambda: tmp_path)
    a, b = tmp_path / 'one', tmp_path / 'two'
    a.mkdir()
    b.mkdir()
    first = rs.RuntimeIdentity(tmp_path / 'python1', '0.7.5', '3.13.1', frozenset({Tag('py3', 'none', 'any')}))
    second = rs.RuntimeIdentity(tmp_path / 'python2', '0.7.5', '3.13.1', first.tags)
    def status(runtime):
        eligible = runtime == second
        return rs.ReleaseStatus(runtime.installed_version, None, '0.7.6' if eligible else None, None,
            'available' if eligible else 'current', 'official guide', 'official notes')
    monkeypatch.setattr(rs, 'read_release_status', status)
    state = tray.snapshot((tray.Binding(first, a), tray.Binding(second, b)), claim=True)
    assert len(state['connections']) == 2
    assert state['balloon']['id'] == state['connections'][1]['id']
    assert state['connections'][1]['vault'] == str(b)
    assert tray.snapshot((tray.Binding(second, b),), claim=True)['balloon'] is None
    assert rs.take_notice(second, channel='agent')


def test_widget_uses_existing_vault_only_and_standalone_works_without_server(tmp_path, monkeypatch):
    from symbiosis_brain.update import tray_state as tray

    monkeypatch.setattr(rs, '_directory', lambda: tmp_path)
    monkeypatch.setenv('SYMBIOSIS_BRAIN_UPDATE_CHECK', 'off')
    runtime = rs.RuntimeIdentity(tmp_path / 'python', '0.7.5', '3.13.1', frozenset({Tag('py3', 'none', 'any')}))
    vault = tmp_path / 'vault'
    vault.mkdir()
    tray.remember(tmp_path, tray.Binding(runtime, vault))
    state = tray.snapshot(tray.known_bindings(tmp_path), claim=True)
    assert [(c['vault'], c['state']) for c in state['connections']] == [(str(vault), 'disabled')]
    vault.rmdir()
    assert tray.known_bindings(tmp_path) == ()
    assert not vault.exists()
    assert tray.snapshot((tray.Binding(runtime, None),), claim=True)['connections'][0]['vault'] is None


def test_registered_vault_change_disables_old_folder_even_when_directory_exists(tmp_path):
    from symbiosis_brain.update import tray_state as tray
    from symbiosis_brain.update.inventory import ProfileRoots
    from tests.test_update_inventory import binding, dump, manifest, runtime

    home = tmp_path / 'home'
    old, new = tmp_path / 'old', tmp_path / 'new'
    old.mkdir()
    new.mkdir()
    python, package = runtime(tmp_path / 'runtime')
    registry = home / '.claude.json'
    dump(registry, {'mcpServers': {'symbiosis-brain': binding(python, old)}})
    observed = tray.Binding(rs.RuntimeIdentity(python.parent.parent, '0.7.4', '3.13.12', frozenset()), old, package.parent)
    state = tmp_path / 'desktop-1'
    tray.remember(state, observed)
    roots, m = ProfileRoots(home=home), manifest(tmp_path)
    assert tray.current_view(state, roots, m)['connections'][0]['vault'] == str(old)
    assert tray.folder_for(state, observed.id, roots, m) == old
    dump(registry, {'mcpServers': {'symbiosis-brain': binding(python, new)}})
    assert old.is_dir()
    assert tray.current_view(state, roots, m)['connections'][0]['vault'] is None
    assert tray.folder_for(state, observed.id, roots, m) is None
    registry.unlink()
    assert tray.folder_for(state, observed.id, roots, m) is None


@pytest.mark.parametrize('change', ['vault', 'removed', 'conflicting-project', 'other-profile', 'process-exited'])
def test_active_standard_bare_claude_vault_is_revalidated(tmp_path, monkeypatch, change):
    from symbiosis_brain.update import tray_state as tray
    from symbiosis_brain.update.inventory import ProfileRoots
    from tests.test_update_inventory import dump, manifest, runtime

    home = tmp_path / 'home'
    old, new = tmp_path / 'old', tmp_path / 'new'
    old.mkdir()
    new.mkdir()
    python, package = runtime(tmp_path / 'runtime')
    registry = home / '.claude.json'
    entry = {'command': 'symbiosis-brain', 'args': ['serve', '--vault', str(old)], 'type': 'stdio'}
    registered = {'mcpServers': {'symbiosis-brain': entry}}
    dump(registry, registered)
    roots = ProfileRoots(home=home)
    monkeypatch.setattr(tray, '_process_birth', lambda pid: 123 if pid == os.getpid() else None, raising=False)
    runtime_id = rs.RuntimeIdentity(python.parent.parent, '0.7.4', '3.13.12', frozenset())
    state = tmp_path / 'desktop-1'
    m = manifest(tmp_path)
    observed = tray.server_binding(runtime_id, old, package.parent, roots)
    tray.remember(state, observed)
    assert tray.current_view(state, roots, m)['connections'][0]['vault'] == str(old)
    assert tray.folder_for(state, observed.id, roots, m) == old
    if change == 'vault':
        entry['args'][-1] = str(new)
        dump(registry, registered)
    elif change == 'removed':
        registry.unlink()
    elif change == 'other-profile':
        registry.unlink()
        other = tmp_path / 'other-profile'
        dump(other / '.claude.json', registered)
        roots = ProfileRoots(home=home, claude=(other,))
    elif change == 'process-exited':
        monkeypatch.setattr(tray, '_process_birth', lambda pid: None)
    else:
        registered['projects'] = {str(tmp_path / 'project'): {'mcpServers': {
            'symbiosis-brain': {**entry, 'args': ['serve', '--vault', str(new)]}}}}
        dump(registry, registered)
    assert old.is_dir()
    assert tray.current_view(state, roots, m)['connections'][0]['vault'] is None
    assert tray.folder_for(state, observed.id, roots, m) is None


def test_standalone_uses_unique_registered_vault_without_adopting_other_runtime_version(tmp_path, monkeypatch):
    from symbiosis_brain.update import tray_state as tray
    from symbiosis_brain.update.inventory import ProfileRoots, inspect_existing
    from tests.test_update_inventory import binding, dump, manifest, runtime

    home = tmp_path / 'home'
    vault = tmp_path / 'Space in knowledge folder'
    vault.mkdir()
    second = tmp_path / 'other vault'
    second.mkdir()
    python, package = runtime(tmp_path / 'editable-runtime')
    dump(package.parent / 'symbiosis_brain-0.7.4.dist-info/direct_url.json', {
        'url': 'file:///synthetic-checkout', 'dir_info': {'editable': True}})
    observed = rs.RuntimeIdentity(tmp_path / 'widget-runtime', '0.7.5', '3.13.12', frozenset())
    monkeypatch.setattr(rs, 'current_runtime', lambda **_: observed)
    config = home / '.claude.json'
    first = binding(python, vault)
    dump(config, {'mcpServers': {'symbiosis-brain': first}, 'projects': {str(tmp_path / 'project'): {
        'mcpServers': {'symbiosis-brain': first}}}})
    roots, m = ProfileRoots(home=home), manifest(tmp_path)
    state = tmp_path / 'desktop-1'
    assert all(not g.runtimes for g in inspect_existing(m, roots).groups)  # Editable remains blocked for updates.
    before = config.read_bytes()
    row, = tray.current_view(state, roots, m)['connections']
    assert (row['vault'], row['installed'], row['runtime']) == (str(vault), '0.7.5', str(observed.prefix))
    assert tray.folder_for(state, row['id'], roots, m) == vault
    assert config.read_bytes() == before and not state.exists()

    dump(config, {'mcpServers': {'symbiosis-brain': first}, 'projects': {str(tmp_path / 'project'): {
        'mcpServers': {'symbiosis-brain': binding(python, second)}}}})
    assert tray.current_view(state, roots, m)['connections'][0]['vault'] is None
    assert tray.folder_for(state, row['id'], roots, m) is None
    dump(config, {'mcpServers': {'symbiosis-brain': binding(python, second)}})
    changed, = tray.current_view(state, roots, m)['connections']
    assert changed['vault'] == str(second)
    assert vault.is_dir() and tray.folder_for(state, row['id'], roots, m) is None
    assert tray.folder_for(state, changed['id'], roots, m) == second

    dump(config, {'mcpServers': {'symbiosis-brain': first}, 'projects': {str(tmp_path / 'project'): {
        'mcpServers': {'symbiosis-brain': {**first, 'env': {'SYMBIOSIS_BRAIN_VAULT': str(second)}}}}}})
    assert tray.current_view(state, roots, m)['connections'][0]['vault'] is None
    assert tray.folder_for(state, row['id'], roots, m) is None

    dump(config, {'mcpServers': {'symbiosis-brain': first}})
    vault.rmdir()
    assert tray.folder_for(state, row['id'], roots, m) is None
    config.unlink()
    assert tray.current_view(state, roots, m)['connections'][0]['vault'] is None
    assert tray.folder_for(state, changed['id'], roots, m) is None


def test_non_windows_start_is_passive(monkeypatch, tmp_path):
    from symbiosis_brain.update import tray_state as tray

    monkeypatch.setattr(tray, '_WINDOWS', False)
    monkeypatch.setattr(tray, '_desktop_session', lambda: pytest.fail('must not inspect a desktop'))
    assert not tray.start(vault=tmp_path, automatic=True)


def test_headless_windows_does_not_schedule_launch(monkeypatch, tmp_path):
    from symbiosis_brain.update import tray_state as tray

    monkeypatch.setattr(tray, '_WINDOWS', True)
    monkeypatch.setenv('SESSIONNAME', 'Services')
    monkeypatch.setattr(tray, '_launch', lambda *_: pytest.fail('must not launch on a headless session'))
    assert not tray.start(vault=tmp_path, automatic=True)
    assert not tray.start()


@pytest.mark.skipif(sys.platform != 'win32', reason='inbox PowerShell only')
def test_tray_launcher_executes_powershell_script(monkeypatch, tmp_path):
    from symbiosis_brain.update import tray_state as tray

    windows = tmp_path / 'windows'
    windows.mkdir()
    (windows / 'widget.ps1').write_text('''
param([string]$Python, [string]$State, [switch]$Automatic)
$ErrorActionPreference = 'Stop'
[IO.File]::WriteAllText([IO.Path]::Combine($State, 'sentinel.txt'), "$Python|$Automatic")
''', encoding='ascii')
    monkeypatch.setattr(tray, '__file__', str(tmp_path / 'tray_state.py'))
    monkeypatch.setattr(tray, '_desktop_session', lambda: 1)
    monkeypatch.setattr(rs, '_directory', lambda: tmp_path / 'state')

    env = os.environ.copy()
    env.update(dict.fromkeys(('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP'), str(tmp_path)))
    popen = subprocess.Popen
    children = []

    def launch(*args, **kwargs):
        child = popen(*args, **kwargs, env=env)
        children.append(child)
        return child

    monkeypatch.setattr(tray.subprocess, 'Popen', launch)
    assert tray._launch(None, automatic=True)
    child, = children
    try:
        assert child.wait(timeout=15) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    sentinel = tmp_path / 'state' / 'desktop-1' / 'sentinel.txt'
    assert sentinel.is_file(), 'PowerShell exited without executing the script'
    assert sentinel.read_text(encoding='utf-8') == f'{sys.executable}|True'


@pytest.mark.skipif(sys.platform != 'win32', reason='inbox WinForms only')
def test_packaged_winforms_controls_construct_hidden_without_notifying(tmp_path):
    from symbiosis_brain.update import tray_state as tray

    source = Path(tray.__file__).with_name('windows')
    for asset in ('brain-hats.png', 'brain.ico'):
        shutil.copyfile(source / asset, tmp_path / asset)
    code = (source / 'widget.ps1').read_text(encoding='utf-8')
    # Exercise genuine controls and event registration, but do not register an icon,
    # pump events, run workers, or use the real app's mutex in this test.
    assert code.count('$tray.Visible = $true') == code.count('$timer.Start()') == 1
    assert code.count('[Windows.Forms.Application]::Run()') == 1
    code = code.replace(r'Local\SymbiosisBrain', rf'Local\Fixture-{tmp_path.name}-SymbiosisBrain')
    code = code.replace('$tray.Visible = $true', 'if ($tray.Visible) { throw "tray was shown" }')
    code = code.replace('$timer.Start()', '''
    if ($form.Visible) { throw "form was shown" }
    if (-not $brainIcon -or $tray.Icon -ne $brainIcon) { throw "brain tray icon not installed" }
    $bitmapPath = Join-Path $PSScriptRoot 'brain-hats.png'
    $probe = [IO.File]::Open($bitmapPath, 'Open', 'ReadWrite', 'None')
    $probe.Dispose()
    if ($art.Image.Width -ne 340) { throw "bitmap is not usable" }
    $now = [DateTime]::UtcNow
    $deadline = $now.AddDays(1)
    $stamp = WatchStamp
    if (CheckDue ($now.AddMinutes(1)) $deadline $stamp $stamp $false) { throw "idle launched work" }
    if (-not (CheckDue $deadline $deadline $stamp $stamp $false)) { throw "daily check is missing" }
    if (-not (CheckDue $now $deadline $stamp $stamp $true)) { throw "open did not request a check" }
    $script:watch = @((Join-Path $State 'synthetic.json'))
    $before = WatchStamp
    [IO.File]::WriteAllText($script:watch[0], '{}')
    if (-not (CheckDue $now $deadline (WatchStamp) $before $false)) { throw "file change was ignored" }
    $script:updatingChoices = $true
    # Keep the CI probe on hidden controls. Forcing a native render with
    # DrawToBitmap depends on a usable desktop; captures belong to UI acceptance.
    foreach ($dpi in 96, 120, 144, 192) {
        $installed.Text = 'Installed version 0.7.5'
        $checked.Text = 'Last checked: 12/05/2026 10:30'
        $status.Text = 'Up to date'
        LayoutWidget $dpi $false $true $false
        $normal = $form.ClientSize.Height
        if ($form.FormBorderStyle -ne 'None' -or $bar.Width -ne $form.ClientSize.Width -or
            $footer.Width -ne $form.ClientSize.Width -or $footer.Bottom -ne $normal) { throw "layout at $dpi" }
        foreach ($button in $folder, $check, $hide) {
            $textSize = [Windows.Forms.TextRenderer]::MeasureText($button.Text.Replace('&', ''), $button.Font)
            if ($button.Width -le $textSize.Width -or $button.Height -le $textSize.Height) { throw "clipped action at $dpi" }
        }
        $status.Text = 'Version 0.7.6 available'
        LayoutWidget $dpi $true $false $false
        $update = $form.ClientSize.Height
        $chooser.Items.Clear()
        [void]$chooser.Items.Add('Synthetic connection')
        LayoutWidget $dpi $true $false $true
        $chooser.SelectedIndex = 0
        $size = $form.ClientSize
        LayoutWidget $dpi $true $false $true
        if ($form.ClientSize -ne $size) { throw "layout grows on redraw at $dpi" }
        if ($update -le $normal -or $form.ClientSize.Height -le $update) { throw "empty rows at $dpi" }
    }
    if (-not $install -or $install.Bounds.IntersectsWith($copy.Bounds)) { throw 'missing or overlapping update action' }
    # Invoke the registered Click on hidden controls; PerformClick requires a visible parent.
    $click = [Windows.Forms.Button].GetMethod('OnClick', [Reflection.BindingFlags]'Instance,NonPublic')
    $script:rows = @([pscustomobject]@{ id='test'; target='0.7.9'; prompt='update' })
    $script:selected = 'test'
    $script:job = @{ process='checking' }
    $click.Invoke($install, @([EventArgs]::Empty))
    if ($script:job.process -ne 'checking') { throw 'started while checking' }
    $script:job = $null
    $click.Invoke($install, @([EventArgs]::Empty))
    $worker = $script:job.process
    $click.Invoke($install, @([EventArgs]::Empty))
    StartCheck $false
    if (-not $worker -or $worker -ne $script:job.process -or $install.Enabled -or $check.Enabled) { throw 'update not exclusive' }
    if (-not $worker.WaitForExit(5000) -or $script:job.output.Result.Trim() -ne '123456') { throw 'worker not invoked' }
    $tick = [Windows.Forms.Timer].GetMethod('OnTick', [Reflection.BindingFlags]'Instance,NonPublic')
    $timer.Enabled = $true
    $tick.Invoke($timer, @([EventArgs]::Empty))
    $timer.Stop()
    if ($script:shown -ne '123456' -or $script:job -or -not $install.Enabled) { throw 'update result was lost' }
    "hidden controls OK"
    ''')
    code = code.replace('[Windows.Forms.Application]::Run()', '')
    for checkpoint, line in (
        ('script started', "$ErrorActionPreference = 'Stop'"),
        ('resolving identity', '$identity = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value'),
        ('creating mutex', '$mutex = [Threading.Mutex]::new'),
        ('creating show event', '$show = [Threading.EventWaitHandle]::new'),
        ('acquiring fixture mutex', 'try { $master = $mutex.WaitOne(0) }'),
        ('loading WinForms', 'Add-Type -AssemblyName System.Windows.Forms, System.Drawing'),
        ('constructing form', '$form = New-Object Windows.Forms.Form'),
        ('checking layout', 'foreach ($dpi in 96, 120, 144, 192) {'),
        ('disposing controls', 'if ($timer) { $timer.Dispose() }'),
    ):
        assert code.count(line) == 1
        code = code.replace(line, f'[Console]::WriteLine(\'{checkpoint}\'); {line}')
    # Bypass first-use module discovery in the isolated PowerShell process.
    code = code.replace("$ErrorActionPreference = 'Stop'", '''$ErrorActionPreference = 'Stop'
$PSModuleAutoLoadingPreference = 'None'
[Console]::WriteLine('importing inbox modules')
Import-Module -Name "$PSHOME/Modules/Microsoft.PowerShell.Utility/Microsoft.PowerShell.Utility.psd1",
                    "$PSHOME/Modules/Microsoft.PowerShell.Management/Microsoft.PowerShell.Management.psd1"
''')
    # Never run the installed application in the control probe.
    command = '-I -m symbiosis_brain.update.command --tray'
    assert code.count(command) == 1
    code = code.replace(command, '-I -c "print(123456)"')
    dialog = "[void][Windows.Forms.MessageBox]::Show($form, $message, 'Symbiosis Brain update')"
    assert code.count(dialog) == 1
    code = code.replace(dialog, 'if ($timer.Enabled) { throw "nested update tick" }; $script:shown = $message')
    path = tmp_path / 'probe.ps1'
    path.write_text(code, encoding='utf-8')
    env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
    env.update({k: str(tmp_path) for k in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP')})
    system32 = Path(env['SystemRoot']) / 'System32'
    inbox_powershell = system32 / 'WindowsPowerShell/v1.0'
    # Keep module discovery deterministic without reading host or user modules.
    env['PATH'] = os.pathsep.join(map(str, (system32, inbox_powershell)))
    env['PSModulePath'] = str(inbox_powershell / 'Modules')
    pwsh = inbox_powershell / 'powershell.exe'
    try:
        output = subprocess.run([str(pwsh), '-NoProfile', '-NonInteractive', '-STA', '-File', str(path),
                                 '-Python', sys.executable, '-State', str(tmp_path), '-Automatic'],
                                cwd=tmp_path, env=env, encoding='utf-8', errors='replace', capture_output=True, timeout=15)
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f'Hidden WinForms probe timed out: stdout={exc.stdout!r}; stderr={exc.stderr!r}', pytrace=False)
    assert output.returncode == 0, (output.stdout, output.stderr)
    assert 'hidden controls OK' in output.stdout
