param([Parameter(Mandatory=$true)][string]$Python, [Parameter(Mandatory=$true)][string]$State, [switch]$Automatic)
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$mutex = [Threading.Mutex]::new($false, "Local\SymbiosisBrainTray-$identity")
$show = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::AutoReset, "Local\SymbiosisBrainShow-$identity")
$master = $false
try {
    try { $master = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $master = $true }
    if (-not $master) {
        if (-not $Automatic) { [void]$show.Set() }
        return
    }
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    [Windows.Forms.Application]::EnableVisualStyles()
    $plum = [Drawing.ColorTranslator]::FromHtml('#50333b')
    $cream = [Drawing.ColorTranslator]::FromHtml('#fcf7ee')
    $berry = [Drawing.ColorTranslator]::FromHtml('#7a4058')
    $form = New-Object Windows.Forms.Form
    $form.Text = 'Symbiosis Brain'
    $form.Font = New-Object Drawing.Font('Segoe UI', 9)
    $form.ForeColor = $plum
    $form.BackColor = [Drawing.ColorTranslator]::FromHtml('#fffcf8')
    # LayoutWidget scales the entire client area, including nested panels. Do not
    # also let WinForms autoscale the form independently of those bounds.
    $form.AutoScaleMode = 'None'
    $form.FormBorderStyle = 'None'
    $form.KeyPreview = $true
    $form.StartPosition = 'CenterScreen'
    $form.ShowInTaskbar = $false

    function MakeControl($type, $text, $parent = $form) {
        $control = New-Object "Windows.Forms.$type"
        $control.Text = $text
        $control.AccessibleName = $text
        $parent.Controls.Add($control)
        return $control
    }
    $bar = MakeControl Panel ''
    $bar.BackColor = $cream
    $art = MakeControl PictureBox '' $bar
    $art.AccessibleName = 'Three agents in brain hats'
    $sourceImage = [Drawing.Image]::FromFile((Join-Path $PSScriptRoot 'brain-hats.png'))
    try { $art.Image = [Drawing.Bitmap]::new($sourceImage) } finally { $sourceImage.Dispose() }
    $art.SizeMode = 'Zoom'
    $brand = MakeControl Label 'Symbiosis Brain' $bar
    $brand.Font = New-Object Drawing.Font('Segoe UI', 10, [Drawing.FontStyle]::Bold)
    $brand.TextAlign = 'MiddleLeft'
    $hide = MakeControl Button '&Hide' $bar
    $hide.Add_Click({ $form.Hide() })
    $form.CancelButton = $hide
    $form.Add_KeyDown({ param($sender, $key) if ($key.KeyCode -eq 'Escape' -and -not $chooser.DroppedDown) {
        $key.SuppressKeyPress = $true; $sender.Hide()
    } })

    foreach ($drag in $bar, $art, $brand) {
        $drag.Add_MouseDown({ param($sender, $eventArgs)
            if ($eventArgs.Button -eq 'Left') {
                $script:dragOffset = [Drawing.Point]::Subtract([Windows.Forms.Cursor]::Position, [Drawing.Size]::new($form.Location))
                $sender.Capture = $true
            }
        })
        $drag.Add_MouseMove({ param($sender, $eventArgs)
            if ($sender.Capture -and $eventArgs.Button -eq 'Left' -and $script:dragOffset) {
                $form.Location = [Drawing.Point]::Subtract([Windows.Forms.Cursor]::Position, [Drawing.Size]::new($script:dragOffset))
            }
        })
        $drag.Add_MouseUp({ param($sender) $sender.Capture = $false; $script:dragOffset = $null })
    }

    $installed = MakeControl Label 'Installed version'
    $status = MakeControl Label 'Not checked yet'
    $status.Font = New-Object Drawing.Font('Segoe UI', 12, [Drawing.FontStyle]::Bold)
    $checked = MakeControl Label ''
    $chooser = MakeControl ComboBox 'Choose a connection'
    $chooser.AccessibleName = 'Choose a Brain connection'
    $chooser.DropDownStyle = 'DropDownList'
    $notes = MakeControl LinkLabel "&What's new"
    $notes.LinkColor = $plum
    $install = MakeControl Button '&Update Brain'
    $copy = MakeControl Button '&Copy request for agent'
    $footer = MakeControl Panel ''
    $footer.BackColor = [Drawing.ColorTranslator]::FromHtml('#faf5f2')
    $folder = MakeControl Button '&Open knowledge folder' $footer
    $check = MakeControl Button 'Check for &updates' $footer
    if ([Windows.Forms.SystemInformation]::HighContrast) {
        $form.BackColor = $bar.BackColor = $footer.BackColor = [Drawing.SystemColors]::Window
        $form.ForeColor = [Drawing.SystemColors]::WindowText
        $notes.LinkColor = [Drawing.SystemColors]::HotTrack
    } else {
        $form.Opacity = 0.97
        foreach ($button in $hide, $install, $copy, $folder, $check) {
            $button.FlatStyle = 'Flat'
            $button.FlatAppearance.BorderColor = [Drawing.ColorTranslator]::FromHtml('#d5c6c1')
            $button.BackColor = [Drawing.ColorTranslator]::FromHtml('#fffcf8')
        }
        $install.BackColor = $berry
        $install.ForeColor = [Drawing.Color]::White
    }

    function LayoutWidget([int]$dpi, [bool]$update, [bool]$lastCheck, [bool]$choose) {
        function Px($value) { [int][Math]::Round($value * $dpi / 96.0) }
        function ActionTextSize($button) {
            [Windows.Forms.TextRenderer]::MeasureText($button.Text.Replace('&', ''), $button.Font)
        }
        function ActionWidth($button) { (ActionTextSize $button).Width + (Px 16) }
        $pad = Px 14
        $gap = Px 8
        $folderWidth = ActionWidth $folder
        $checkWidth = ActionWidth $check
        $hideWidth = [Math]::Max((Px 60), (ActionWidth $hide))
        $logoWidth = Px 85
        $headerMin = 3 * $gap + $logoWidth + $hideWidth + $brand.PreferredWidth
        $width = [Math]::Max((Px 350), [Math]::Max($headerMin, 2 * $pad + $gap + $folderWidth + $checkWidth))
        $inner = $width - 2 * $pad
        $actionHeight = [Math]::Max((Px 29), (ActionTextSize $check).Height + (Px 10))
        $header = [Math]::Max((Px 48), $actionHeight + 2 * $gap)
        $form.SuspendLayout()
        $bar.SetBounds(0, 0, $width, $header)
        $art.SetBounds($gap, [int](($header - (Px 36)) / 2), $logoWidth, (Px 36))
        $brand.SetBounds(2 * $gap + $logoWidth, 0, $width - $logoWidth - $hideWidth - 3 * $gap, $header)
        $hide.SetBounds($width - $gap - $hideWidth, [int](($header - $actionHeight) / 2), $hideWidth, $actionHeight)
        $y = $header + $pad
        foreach ($label in $installed, $status) {
            $height = $label.GetPreferredSize([Drawing.Size]::new($inner, 0)).Height + (Px 2)
            $label.SetBounds($pad, $y, $inner, $height)
            $y += $height
        }
        $chooser.Visible = $choose
        $checked.Visible = $lastCheck -and -not $update
        $notes.Visible = $copy.Visible = $install.Visible = $update
        if ($choose) {
            $y += $gap
            $chooser.SetBounds($pad, $y, $inner, $chooser.PreferredHeight)
            $y += $chooser.Height
        }
        if ($update) {
            $y += $gap
            $notes.SetBounds($pad, $y, $inner, $notes.PreferredHeight)
            $y += $notes.Height + $gap
            $install.SetBounds($pad, $y, $inner, $actionHeight)
            $y += $actionHeight + $gap
            $copy.SetBounds($pad, $y, $inner, $actionHeight)
            $y += $actionHeight
        } elseif ($lastCheck) {
            $checked.SetBounds($pad, $y, $inner, $checked.PreferredHeight)
            $y += $checked.Height
        }
        $y += $pad
        $footerHeight = $actionHeight + 2 * $gap
        $footer.SetBounds(0, $y, $width, $footerHeight)
        $folder.SetBounds($pad, $gap, $folderWidth, $actionHeight)
        $check.SetBounds($width - $pad - $checkWidth, $gap, $checkWidth, $actionHeight)
        $form.ClientSize = [Drawing.Size]::new($width, $y + $footerHeight)
        $form.ResumeLayout($false)
    }
    $script:rows = @()
    $script:selected = $null
    $script:origin = $null
    $script:job = $null
    $script:updatingChoices = $false
    $script:statusText = @{ available='Update available'; current='Up to date'; never_checked='Not checked yet';
        stale='Status is stale'; offline='Could not check for updates'; disabled='Checks disabled'; guide_pending='Update guide not ready' }

    function DrawView {
        $row = $script:rows | Where-Object { $_.id -eq $script:selected } | Select-Object -First 1
        $installed.Text = if ($row) { 'Installed version ' + $row.installed } else { 'Symbiosis Brain' }
        $status.Text = if ($row -and $row.target) { 'Version ' + $row.target + ' available' }
            elseif ($row) { $script:statusText[$row.state] }
            elseif ($script:rows.Count -gt 1) { 'Choose a connection' }
            else { 'Not checked yet' }
        $checked.Text = if ($row -and $row.checked) { 'Last checked: ' + ([DateTimeOffset]::Parse($row.checked)).ToLocalTime().ToString('g') } else { '' }
        $graphics = $form.CreateGraphics()
        try { LayoutWidget ([int]$graphics.DpiX) ([bool]($row -and $row.prompt)) ([bool]($row -and $row.checked)) ($script:rows.Count -gt 1) }
        finally { $graphics.Dispose() }
        $folder.Enabled = [bool]($row -and $row.vault -and [IO.Directory]::Exists($row.vault))
    }
    function ShowWidget([string]$origin) {
        if ($origin) { $script:selected = $origin }
        elseif ($script:rows.Count -eq 1) { $script:selected = $script:rows[0].id }
        elseif (-not $form.Visible) { $script:selected = $null }
        $chooser.SelectedIndex = -1
        for ($i=0; $i -lt $script:rows.Count; $i++) {
            if ($script:rows[$i].id -eq $script:selected) { $chooser.SelectedIndex = $i; break }
        }
        DrawView
        $form.Show()
        $form.Activate()
        if ($chooser.Visible -and $chooser.SelectedIndex -lt 0) { [void]$chooser.Focus() }
        $script:reload = $true
    }
    $chooser.Add_SelectedIndexChanged({
        if (-not $script:updatingChoices -and $chooser.SelectedIndex -ge 0) {
            $script:selected = $script:rows[$chooser.SelectedIndex].id
            DrawView
        }
    })
    $folder.Add_Click({
        $row = $script:rows | Where-Object { $_.id -eq $script:selected } | Select-Object -First 1
        if ($row -and $row.vault) { StartCheck $false $row.id }
    })
    $notes.Add_LinkClicked({
        $row = $script:rows | Where-Object { $_.id -eq $script:selected } | Select-Object -First 1
        if ($row.release_url -cmatch '^https://github\.com/Krill113/symbiosis-brain/releases/tag/v[0-9.]+(?:post[0-9]+)?$') {
            try { Start-Process $row.release_url } catch { $status.Text = 'Could not open release notes' }
        }
    })
    $copy.Add_Click({
        $row = $script:rows | Where-Object { $_.id -eq $script:selected } | Select-Object -First 1
        if ($row -and $row.prompt) {
            try { [Windows.Forms.Clipboard]::SetText($row.prompt) } catch { $status.Text = 'Clipboard is busy; try again' }
        }
    })
    $form.Add_FormClosing({ param($sender, $eventArgs) $eventArgs.Cancel = $true; $sender.Hide() })

    $tray = New-Object Windows.Forms.NotifyIcon
    $tray.Text = 'Symbiosis Brain'
    $brainIcon = [Drawing.Icon]::new((Join-Path $PSScriptRoot 'brain.ico'), [Windows.Forms.SystemInformation]::SmallIconSize)
    $tray.Icon = $brainIcon
    $menu = New-Object Windows.Forms.ContextMenuStrip
    [void]$menu.Items.Add('Open Symbiosis Brain', $null, { ShowWidget '' })
    [void]$menu.Items.Add('Exit tray', $null, { [Windows.Forms.Application]::ExitThread() })
    $tray.ContextMenuStrip = $menu
    $tray.Add_MouseClick({ param($s, $e) if ($e.Button -eq 'Left') { ShowWidget '' } })
    $tray.Add_BalloonTipClicked({ if ($script:origin) { ShowWidget $script:origin; $script:origin = $null } })
    $tray.Add_BalloonTipClosed({ $script:origin = $null })
    $tray.Visible = $true

    $script:watch = @((Join-Path (Split-Path -Parent $State) 'public.json'), $State)
    function WatchStamp {
        $parts = foreach ($path in $script:watch) {
            $item = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
            if ($item) { "$($item.LastWriteTimeUtc.Ticks):$($item.Length)" } else { '-' }
        }
        return ($parts -join '|')
    }
    function CheckDue($now, $deadline, $stamp, $previous, [bool]$opened) {
        return ($opened -or $now -ge $deadline -or $stamp -ne $previous)
    }
    function StartCheck([bool]$refresh, [string]$folderId = '', [switch]$Apply) {
        if ($script:job) { return }
        $proc = New-Object Diagnostics.Process
        $proc.StartInfo.FileName = $Python
        if ($Apply) {
            $proc.StartInfo.Arguments = '-I -m symbiosis_brain.update.command --tray'
            $proc.StartInfo.StandardOutputEncoding = [Text.Encoding]::UTF8
        } else {
            $proc.StartInfo.Arguments = '-I -m symbiosis_brain.update.tray_state "' + $State + '"'
            if ($refresh) { $proc.StartInfo.Arguments += ' --refresh' }
            if ($script:origin) { $proc.StartInfo.Arguments += ' --no-balloon' }
            if ($folderId -cmatch '^[0-9a-f]{64}$') { $proc.StartInfo.Arguments += ' --folder ' + $folderId }
        }
        $proc.StartInfo.WorkingDirectory = $State
        $proc.StartInfo.UseShellExecute = $false
        $proc.StartInfo.CreateNoWindow = $true
        $proc.StartInfo.RedirectStandardOutput = $true
        try {
            [void]$proc.Start()
            $script:job = @{ process=$proc; output=$proc.StandardOutput.ReadToEndAsync(); folder=$folderId; apply=[bool]$Apply }
            $install.Enabled = $check.Enabled = $folder.Enabled = $false
            if ($Apply) { $status.Text = 'Updating Brain...'; $chooser.Enabled = $false }
        } catch { $proc.Dispose(); $status.Text = 'Could not start Brain' }
    }
    $install.Add_Click({
        $row = $script:rows | Where-Object { $_.id -eq $script:selected } | Select-Object -First 1
        if ($row.target) { StartCheck $false -Apply }
    })
    $check.Add_Click({ StartCheck $true })
    $timer = New-Object Windows.Forms.Timer
    $timer.Interval = 250
    $timer.Add_Tick({
        if ($show.WaitOne(0)) { ShowWidget '' }
        if ($script:origin -and [DateTime]::UtcNow -ge $script:originUntil) { $script:origin = $null }
        if (-not $script:job) {
            $now = [DateTime]::UtcNow
            if ($now -lt $script:nextPoll -and -not $script:reload) { return }
            $script:nextPoll = $now.AddSeconds(2)
            $stamp = WatchStamp
            if (CheckDue $now $script:next $stamp $script:stamp $script:reload) {
                if ($now -ge $script:next) { $script:next = $now.AddDays(1) }
                $script:stamp = $stamp
                $script:reload = $false
                StartCheck $false
            }
            return
        }
        if (-not $script:job.process.HasExited -or -not $script:job.output.IsCompleted) { return }
        try {
            if ($script:job.apply) {
                # The external updater inherits stdout; EOF, not launcher exit, signals completion.
                $message = $script:job.output.Result.Trim()
                if (-not $message) { $message = 'No update result. Run symbiosis-brain update to check.' }
                $script:reload = $true
                # A modal dialog pumps messages, including this timer's next tick.
                $timer.Stop()
                try { [void][Windows.Forms.MessageBox]::Show($form, $message, 'Symbiosis Brain update') }
                finally { $timer.Enabled = $true }
                return
            }
            if ($script:job.process.ExitCode -ne 0) { return }
            $view = $script:job.output.Result | ConvertFrom-Json
            if ($script:job.folder) {
                if ($view.folder -and [IO.Directory]::Exists($view.folder)) {
                    Start-Process -FilePath (Join-Path $env:SystemRoot 'explorer.exe') -ArgumentList ('"' + $view.folder + '"')
                } else {
                    $folder.Enabled = $false
                    $status.Text = 'Knowledge folder could not be verified'
                }
                $script:reload = $true
                return
            }
            $script:watch = @((Join-Path (Split-Path -Parent $State) 'public.json'), $State) + @($view.watch)
            $script:stamp = WatchStamp
            $script:rows = @($view.connections)
            if (-not $script:selected -and $script:rows.Count -eq 1) { $script:selected = $script:rows[0].id }
            $script:updatingChoices = $true
            $chooser.Items.Clear()
            foreach ($row in $script:rows) { [void]$chooser.Items.Add(($row.vault + ' | ' + $row.runtime)) }
            for ($i=0; $i -lt $script:rows.Count; $i++) {
                if ($script:rows[$i].id -eq $script:selected) { $chooser.SelectedIndex = $i; break }
            }
            DrawView
            if ($view.balloon -and -not $script:origin) {
                $script:origin = $view.balloon.id
                $script:originUntil = [DateTime]::UtcNow.AddSeconds(45)
                $tray.BalloonTipTitle = 'Symbiosis Brain'
                $tray.BalloonTipText = 'Version ' + $view.balloon.version + ' is available.'
                $tray.ShowBalloonTip(5000)
            }
        } catch { $status.Text = 'Could not check for updates' }
        finally {
            $script:updatingChoices = $false
            $script:job.process.Dispose()
            $script:job = $null
            $chooser.Enabled = $install.Enabled = $check.Enabled = $true
        }
    })
    $script:next = $script:nextPoll = [DateTime]::UtcNow
    $script:reload = $false
    $script:stamp = ''
    $timer.Start()
    [Windows.Forms.Application]::Run() # No Form.Show until explicit user action.
} finally {
    if ($timer) { $timer.Dispose() }
    if ($tray) { $tray.Visible = $false; $tray.Dispose() }
    if ($brainIcon) { $brainIcon.Dispose() }
    if ($menu) { $menu.Dispose() }
    if ($art -and $art.Image) { $art.Image.Dispose() }
    if ($form) { $form.Dispose() }
    if ($master) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    $show.Dispose()
}
