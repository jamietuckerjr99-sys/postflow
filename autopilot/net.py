"""Small HTTP helpers built on the Python standard library."""

import json as jsonlib
import urllib.error
import urllib.parse
import urllib.request
import uuid


class NetworkError(Exception):
    """A request failed or the server sent something we could not use."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status
        self.transient = status is None or status in (429, 500, 502, 503, 504)


def request_raw(method, url, headers=None, body=None, timeout=60):
    """Send a request and return (status, headers, body bytes)."""
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:1000]
        raise NetworkError(f"HTTP {error.code} from {urllib.parse.urlsplit(url).netloc}: {detail}", status=error.code) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise NetworkError(f"Could not reach {urllib.parse.urlsplit(url).netloc}: {error}", status=None) from error


def _parse_json(status, headers, raw):
    if not raw:
        return {}
    try:
        return jsonlib.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise NetworkError("The server sent a reply that is not JSON.") from error


def request_json(method, url, headers=None, json_body=None, form=None, timeout=60):
    """Send a request with a JSON or form body and return the JSON reply."""
    hdrs = dict(headers or {})
    body = None
    if json_body is not None:
        body = jsonlib.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif form is not None:
        body = urllib.parse.urlencode(form).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    return _parse_json(*request_raw(method, url, headers=hdrs, body=body, timeout=timeout))


def request_multipart(url, fields, files, headers=None, timeout=120):
    """POST a multipart form with text fields and one or more files. Returns JSON."""
    boundary = "----postflow" + uuid.uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )
    for name, (filename, content, content_type) in files.items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    hdrs = dict(headers or {})
    hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    return _parse_json(*request_raw("POST", url, headers=hdrs, body=b"".join(chunks), timeout=timeout))
