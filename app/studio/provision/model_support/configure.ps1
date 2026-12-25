param([Parameter(Mandatory)][string]$Destination)

# Run in a separate, non-interactive Windows PowerShell host. Exit codes only.
$ErrorActionPreference = "Stop"

try {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    . (Join-Path $PSScriptRoot "store.ps1")
    [System.Windows.Forms.Application]::EnableVisualStyles()

    $form = [System.Windows.Forms.Form]::new()
    $form.Text = "Paper2Run Studio  ·  本机密钥"
    $form.Font = [System.Drawing.Font]::new("Microsoft YaHei UI", 10)
    $form.ClientSize = [System.Drawing.Size]::new(484, 236)
    $form.FormBorderStyle = "FixedDialog"
    $form.StartPosition = "CenterScreen"
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.TopMost = $true

    $title = [System.Windows.Forms.Label]::new()
    $title.SetBounds(24, 21, 430, 24)
    $title.Text = "DeepSeek API Key"
    $box = [System.Windows.Forms.TextBox]::new()
    $box.SetBounds(24, 51, 436, 28)
    $box.UseSystemPasswordChar = $true
    $box.TabIndex = 0
    $box.MaxLength = 512
    $box.ImeMode = "Disable"
    $note = [System.Windows.Forms.Label]::new()
    $note.SetBounds(24, 91, 436, 78)
    $note.Text = "密钥将以明文保存在当前 Windows 账户的 DSH 私有目录。同一账户下的进程仍可读取。保存时不联网，网页不会收到密钥。"
    $note.ForeColor = [System.Drawing.Color]::FromArgb(62, 72, 83)

    $cancel = [System.Windows.Forms.Button]::new()
    $cancel.SetBounds(254, 179, 96, 34)
    $cancel.Text = "取消"
    $cancel.DialogResult = "Cancel"
    $save = [System.Windows.Forms.Button]::new()
    $save.SetBounds(364, 179, 96, 34)
    $replace = [System.IO.File]::Exists((Join-Path $Destination ".credentials.yaml"))
    $save.Text = if ($replace) { "替换密钥" } else { "保存" }
    $save.Enabled = $false
    $save.DialogResult = "OK"
    $box.Add_TextChanged({
        $save.Enabled = $box.Text.Trim() -cmatch '\Ask-[A-Za-z0-9_-]{16,200}\z'
    })

    $form.Controls.AddRange(@($title, $box, $note, $cancel, $save))
    $form.AcceptButton = $save
    $form.CancelButton = $cancel
    $form.Add_Shown({ $form.Activate(); [void]$box.Focus() })
    if ($form.ShowDialog() -ne "OK") { exit 2 }
    if ($replace) {
        $answer = [System.Windows.Forms.MessageBox]::Show(
            "确认替换 Paper2Run Studio 原有的本机密钥？", "确认替换", "YesNo", "Warning", "Button2"
        )
        if ($answer -ne "Yes") { exit 2 }
    }
    Save-StudioCredential -Directory $Destination -Value $box.Text.Trim() -Replace:$replace
    exit 0
} catch {
    exit 1
} finally {
    if ($box) { $box.Clear() }
    if ($form) { $form.Dispose() }
}
