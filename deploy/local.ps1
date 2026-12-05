param([ValidateSet("all", "codex", "antigravity", "hermes", "deepseekharness", "cursor", "main")][string]$Branch = "all")
$ErrorActionPreference = "Stop"
function Check([string]$step) { if ($LASTEXITCODE -ne 0) { throw "$step failed ($LASTEXITCODE)" } }
$cluster = "mini-agent"
$ctx = "kind-$cluster"
$ports = [ordered]@{"codex"=30081; "antigravity"=30082; "hermes"=30083; "main"=30084; "deepseekharness"=30085; "cursor"=30086}
$pvcs = @{codex="data-lane-1"; antigravity="data-lane-2"; hermes="data-lane-3"; main="data-main"; deepseekharness="data-deepseekharness"; cursor="data-cursor"}
Push-Location (Split-Path $PSScriptRoot)
try {
    git fetch origin
    Check "git fetch"
    docker info --format '{{.ServerVersion}}'
    Check "Docker engine"
    $clusters = kind get clusters
    Check "kind get clusters"
    if ($clusters -notcontains $cluster) {
        kind create cluster --name $cluster --config "$PSScriptRoot/kind.yaml" --wait 3m
        Check "cluster creation"
    }
    $loaded = @{}
    foreach ($ref in $ports.Keys) {
        if ($Branch -ne "all" -and $Branch -ne $ref) { continue }
        $sha = git rev-parse --verify "origin/$ref^{commit}"
        Check "resolve $ref"
        $image = "mini-agent:$sha"
        $ns = "mini-agent"
        $tmp = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString()))
        try {
            git archive --format=zip --output="$tmp/source.zip" $sha
            Check "archive $ref"
            Expand-Archive "$tmp/source.zip" "$tmp/source"
            if (!$loaded.ContainsKey($sha)) {
                docker build -t $image "$tmp/source"
                Check "build $ref"
                kind load docker-image $image --name $cluster
                Check "load image"
                $loaded[$sha] = $true
            }
            $namespaceYaml = kubectl --context $ctx create namespace $ns --dry-run=client -o yaml
            Check "render namespace"
            $namespaceYaml | kubectl --context $ctx apply -f -
            Check "create namespace"
            $manifest = Get-Content "$PSScriptRoot/app.yaml" -Raw
            $manifest.Replace("PVC_NAME",$pvcs[$ref]).Replace("LANE_NAME",$ref).Replace("IMAGE_REF",$image).Replace("NODE_PORT",[string]$ports[$ref]) | kubectl --context $ctx -n $ns apply -f -
            Check "apply $ns"
            kubectl --context $ctx -n $ns rollout status "deployment/$ref" --timeout=180s
            Check "rollout $ns"
            $url = "http://127.0.0.1:" + ($ports[$ref] - 21300)
            $response = Invoke-WebRequest "$url/api/plugins" -UseBasicParsing -TimeoutSec 30
            Write-Host "$ref $sha $url HTTP $($response.StatusCode)"
        } finally {
            $target = $tmp.FullName
            if ((Split-Path $target) -eq ([IO.Path]::GetTempPath().TrimEnd('\')) -and $tmp.Name -match '^[0-9a-f-]{36}$') {
                Remove-Item -LiteralPath $target -Recurse -Force
            }
        }
    }
} finally { Pop-Location }
