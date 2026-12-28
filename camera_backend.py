"""Bounded HA snapshot transport adapted from the Motorized Screen pipeline."""
from urllib import request, parse
import threading

MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_INFLIGHT = 4
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
_LIMIT = threading.BoundedSemaphore(MAX_INFLIGHT)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def snapshot(url, token, eid):
    if not token:
        raise ValueError("Home Assistant is not connected.")
    if not _LIMIT.acquire(blocking=False):
        raise RuntimeError("Camera requests busy.")
    try:
        req = request.Request(url.rstrip("/") + "/api/camera_proxy/" + parse.quote(eid, safe=""),
                              headers={"Authorization": "Bearer " + token, "Accept": "image/*",
                                       "Connection": "close", "Cache-Control": "no-cache"})
        # Never forward HA credentials to a redirected host.
        opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
        with opener.open(req, timeout=4) as resp:
            kind = resp.headers.get_content_type()
            if kind not in IMAGE_TYPES:
                raise ValueError("Camera returned an unsupported image.")
            raw = resp.read(MAX_IMAGE_BYTES + 1)
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("Camera image exceeds limit or is empty.")
        return raw, kind
    finally:
        _LIMIT.release()
