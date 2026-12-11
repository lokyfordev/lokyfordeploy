"""Files LokyForDeploy installs on the server.

Placeholders are written as __NAME__ so they never clash with PHP or shell `$` syntax.
"""

MARKER = "Managed by LokyForDeploy"


def render(template: str, **values: object) -> str:
    for key, value in values.items():
        template = template.replace(f"__{key.upper()}__", str(value))
    return template


SUPERVISE = r"""#!/bin/bash
# Managed by LokyForDeploy. Keeps the Laravel Rust server running.
# Cron runs it every minute and at reboot.
#   ./supervise.sh           start the server if it is not running
#   ./supervise.sh restart   stop it and start it again (after a deploy)
#   ./supervise.sh stop      stop it
#   ./supervise.sh status    show whether it runs
APP="__APP__"
BIN="__BIN__"
PIDF="$APP/storage/server.pid"
LOG="$APP/storage/logs/server.log"

cd "$APP" || exit 1
mkdir -p storage/logs

running() {
    [ -f "$PIDF" ] || return 1
    local pid
    pid=$(cat "$PIDF")
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && grep -q "$BIN" "/proc/$pid/cmdline" 2>/dev/null
}

stop() {
    if running; then
        local pid
        pid=$(cat "$PIDF")
        kill -TERM "$pid"
        for _ in $(seq 1 25); do
            kill -0 "$pid" 2>/dev/null || break
            sleep 1
        done
        kill -0 "$pid" 2>/dev/null && kill -KILL "$pid"
        echo "$(date '+%F %T') stopped pid $pid" >> storage/logs/supervise.log
    fi
    rm -f "$PIDF"
}

start() {
    running && return 0
    if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 52428800 ]; then
        mv -f "$LOG" "$LOG.1"
    fi
    # 9>&- keeps the server from inheriting the lock below.
    setsid nohup "./$BIN" >> "$LOG" 2>&1 < /dev/null 9>&- &
    echo $! > "$PIDF"
    echo "$(date '+%F %T') started pid $!" >> storage/logs/supervise.log
}

status() {
    if running; then
        local pid
        pid=$(cat "$PIDF")
        echo "running pid=$pid $(grep -E '^Threads' /proc/$pid/status | tr -s '\t ' ' ') $(grep -E '^VmRSS' /proc/$pid/status | tr -s '\t ' ' ')"
    else
        echo "stopped"
    fi
}

exec 9> "$APP/storage/supervise.lock"
if [ "${1:-start}" != "status" ]; then
    flock -n 9 || exit 0
fi

case "${1:-start}" in
    stop) stop ;;
    restart) stop; start ;;
    status) status ;;
    *) start ;;
esac
"""


FORWARDER = r"""<?php
/*
 * Managed by LokyForDeploy.
 * Forwards every request that isn't a static file in public/ to the Laravel Rust
 * server on localhost, for hosts that don't allow reverse proxying from .htaccess.
 */

const UPSTREAM = 'http://127.0.0.1:__PORT__';

@ini_set('zlib.output_compression', '0');
@set_time_limit(0);
while (ob_get_level() > 0) {
    ob_end_clean();
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$uri = $_SERVER['REQUEST_URI'] ?? '/';
$host = $_SERVER['HTTP_HOST'] ?? '__DOMAIN__';
$clientIp = $_SERVER['REMOTE_ADDR'] ?? '';

$skip = ['host', 'connection', 'keep-alive', 'transfer-encoding', 'te', 'upgrade',
    'proxy-connection', 'proxy-authorization', 'content-length', 'expect',
    'x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host', 'x-forwarded-port', 'forwarded'];

$incoming = function_exists('getallheaders') ? getallheaders() : [];
if (!$incoming) {
    foreach ($_SERVER as $k => $v) {
        if (str_starts_with($k, 'HTTP_')) {
            $incoming[str_replace('_', '-', substr($k, 5))] = $v;
        }
    }
    if (isset($_SERVER['CONTENT_TYPE'])) {
        $incoming['Content-Type'] = $_SERVER['CONTENT_TYPE'];
    }
}
if (!isset(array_change_key_case($incoming)['authorization']) && !empty($_SERVER['HTTP_AUTHORIZATION'])) {
    $incoming['Authorization'] = $_SERVER['HTTP_AUTHORIZATION'];
}

$contentType = '';
$headers = [];
foreach ($incoming as $name => $value) {
    $lower = strtolower($name);
    if (in_array($lower, $skip, true)) {
        continue;
    }
    if ($lower === 'content-type') {
        $contentType = $value;
    }
    $headers[$lower] = $name . ': ' . $value;
}

$headers['host'] = 'Host: ' . $host;
$headers['x-forwarded-for'] = 'X-Forwarded-For: ' . $clientIp;
$headers['x-forwarded-proto'] = 'X-Forwarded-Proto: https';
$headers['x-forwarded-host'] = 'X-Forwarded-Host: ' . $host;
$headers['x-forwarded-port'] = 'X-Forwarded-Port: 443';
$headers['expect'] = 'Expect:';

$ch = curl_init(UPSTREAM . $uri);
curl_setopt_array($ch, [
    CURLOPT_CUSTOMREQUEST => $method,
    CURLOPT_HTTP_VERSION => CURL_HTTP_VERSION_1_1,
    CURLOPT_FOLLOWLOCATION => false,
    CURLOPT_CONNECTTIMEOUT => 5,
    CURLOPT_TIMEOUT => 0,
    CURLOPT_RETURNTRANSFER => false,
]);

if (!in_array($method, ['GET', 'HEAD'], true)) {
    $body = file_get_contents('php://input');
    if ($body === '' && stripos($contentType, 'multipart/form-data') === 0 && ($_POST || $_FILES)) {
        unset($headers['content-type']);
        $body = rebuild_multipart($_POST, $_FILES);
    }
    curl_setopt($ch, CURLOPT_POSTFIELDS, $body);
} elseif ($method === 'HEAD') {
    curl_setopt($ch, CURLOPT_NOBODY, true);
}
curl_setopt($ch, CURLOPT_HTTPHEADER, array_values($headers));

$dropResponse = ['transfer-encoding', 'connection', 'keep-alive', 'content-length'];
curl_setopt($ch, CURLOPT_HEADERFUNCTION, function ($ch, $line) use ($dropResponse) {
    $len = strlen($line);
    $trimmed = trim($line);
    if ($trimmed === '') {
        return $len;
    }
    if (preg_match('#^HTTP/\S+\s+(\d{3})#', $trimmed, $m)) {
        $code = (int) $m[1];
        if ($code !== 100) {
            http_response_code($code);
        }
        return $len;
    }
    $parts = explode(':', $trimmed, 2);
    if (count($parts) === 2 && !in_array(strtolower(trim($parts[0])), $dropResponse, true)) {
        header($trimmed, false);
    }
    return $len;
});
curl_setopt($ch, CURLOPT_WRITEFUNCTION, function ($ch, $chunk) {
    echo $chunk;
    flush();
    return strlen($chunk);
});

$ok = curl_exec($ch);
if ($ok === false && !headers_sent()) {
    http_response_code(502);
    header('Content-Type: text/plain; charset=utf-8');
    header('Retry-After: 10');
    echo "The application is starting or temporarily unavailable. Please retry in a few seconds.\n";
}
curl_close($ch);

function rebuild_multipart(array $post, array $files): array
{
    $fields = [];
    flatten_fields($post, '', $fields);
    foreach ($files as $field => $file) {
        flatten_files($field, $file['name'], $file['type'], $file['tmp_name'], $file['error'], $fields);
    }
    return $fields;
}

function flatten_fields(array $data, string $prefix, array &$out): void
{
    foreach ($data as $key => $value) {
        $name = $prefix === '' ? (string) $key : $prefix . '[' . $key . ']';
        if (is_array($value)) {
            flatten_fields($value, $name, $out);
        } else {
            $out[$name] = $value;
        }
    }
}

function flatten_files(string $name, $fileName, $type, $tmp, $error, array &$out): void
{
    if (is_array($fileName)) {
        foreach ($fileName as $k => $v) {
            flatten_files($name . '[' . $k . ']', $v, $type[$k], $tmp[$k], $error[$k], $out);
        }
        return;
    }
    if ($error === UPLOAD_ERR_OK && is_uploaded_file($tmp)) {
        $out[$name] = new CURLFile($tmp, $type ?: 'application/octet-stream', $fileName);
    }
}
"""


HTACCESS_PHP = r"""# Managed by LokyForDeploy.
Options -Indexes
DirectoryIndex index.php

<IfModule mod_rewrite.c>
    RewriteEngine On

    # Keep the Authorization header for API tokens.
    RewriteCond %{HTTP:Authorization} .
    RewriteRule .* - [E=HTTP_AUTHORIZATION:%{HTTP:Authorization}]

    # Serve real files in public/ directly, send everything else to the app through index.php.
    RewriteCond %{REQUEST_FILENAME} !-f
    RewriteRule ^ index.php [L,QSA]
</IfModule>

<IfModule mod_lsapi.c>
    php_flag enable_post_data_reading Off
    php_value post_max_size 64M
    php_value upload_max_filesize 64M
    php_value max_execution_time 300
</IfModule>
"""


HTACCESS_PROXY = r"""# Managed by LokyForDeploy.
Options -Indexes

<IfModule mod_rewrite.c>
    RewriteEngine On

    # Serve real files in public/ directly, proxy everything else to the app.
    RewriteCond %{REQUEST_FILENAME} !-f
    RewriteRule ^(.*)$ http://127.0.0.1:__PORT__/$1 [P,L,QSA]
</IfModule>

<IfModule mod_headers.c>
    RequestHeader set X-Forwarded-Proto "https"
</IfModule>
"""
