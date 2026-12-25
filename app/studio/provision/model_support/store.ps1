function Save-StudioCredential {
    param([string]$Directory, [string]$Value, [switch]$Replace)
    if ($Value -cnotmatch '\Ask-[A-Za-z0-9_-]{16,200}\z') { throw "Invalid format" }

    $owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = [System.Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($owner)
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new(
        $owner, "FullControl", "ContainerInherit,ObjectInherit", "None", "Allow"
    ))

    $folder = [System.IO.Directory]::CreateDirectory($Directory, $acl)
    if ($folder.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw "Redirected directory" }
    $target = Join-Path $Directory ".credentials.yaml"
    $marker = Join-Path $Directory ".studio-managed"
    if ($Replace -and -not [System.IO.File]::Exists($marker)) { throw "Unmanaged file" }
    foreach ($file in @($marker, $target)) {
        if ([System.IO.File]::Exists($file) -and
            ([System.IO.File]::GetAttributes($file) -band [System.IO.FileAttributes]::ReparsePoint)) {
            throw "Redirected file"
        }
    }
    $folder.SetAccessControl($acl)
    if (-not [System.IO.File]::Exists($marker)) {
        [System.IO.File]::Open($marker, "CreateNew", "Write", "None").Dispose()
    }
    $temp = Join-Path $Directory ([System.IO.Path]::GetRandomFileName())
    $stream = [System.IO.File]::Open($temp, "CreateNew", "Write", "None")
    try {
        try {
            $text = 'version: 1' + [char]10 + 'refs:' + [char]10 + '  DEEPSEEK_API_KEY: "' + $Value + '"' + [char]10
            $bytes = [System.Text.Encoding]::ASCII.GetBytes($text)
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.Flush($true)
        } finally {
            $stream.Dispose()
        }
        if ($Replace) {
            [System.IO.File]::Replace($temp, $target, [System.Management.Automation.Language.NullString]::Value)
        } else {
            [System.IO.File]::Move($temp, $target)
        }
    } finally {
        if ([System.IO.File]::Exists($temp)) { [System.IO.File]::Delete($temp) }
    }
}
