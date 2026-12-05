# to control and run the files using docker, use ctrl + alt + 1 key to run and ctrl + alt + 2 to run pytest
import time
from urllib.parse import urljoin

import requests

from src.parsing import same_site_url

# Temporary problems on the site's side (or rate limiting) that are worth retrying.
RETRYABLE_STATUS_CODES = (429, 500, 502, 503, 504)

# Limits on what one page fetch may cost (SA-016 g). A hostile or broken site must not be able to hold a run
# until the workflow timeout, fill the runner's memory, or send the scraper to another site.
MAX_PAGE_BYTES = 5 * 1024 * 1024        # a latest-updates page is a few hundred KB at most
FETCH_DEADLINE_SECONDS = 45             # for the whole fetch, including every redirect hop and every read
MAX_REDIRECTS = 3
CHUNK_BYTES = 64 * 1024
REDIRECT_STATUS_CODES = (301, 302, 303, 307, 308)

# Return the page HTML for `url`.

# This function does not swallow temporary failures, because retry() in main.py
# can only retry something that raises:
#     * network problems (timeout, connection error, ...) propagate as requests exceptions
#     * temporary HTTP statuses (429 and 5xx) raise requests.exceptions.HTTPError
#     * a fetch that takes longer than FETCH_DEADLINE_SECONDS raises requests.exceptions.Timeout
# (Worst case a stalled read can add up to the 30 s read timeout on top of the deadline.)
# Permanent problems are printed and return "", since retrying them will not help:
#     * HTTP errors such as 403 and 404
#     * a redirect to another site, or more than MAX_REDIRECTS redirects
#     * a page bigger than MAX_PAGE_BYTES

def fetch_html(url):
    user_agent_header = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
    }
    deadline = time.monotonic() + FETCH_DEADLINE_SECONDS
    current = url

    for _ in range(MAX_REDIRECTS + 1):
        response = requests.get(current, timeout=(5, 30), headers=user_agent_header,
                                allow_redirects=False, stream=True)
        try:
            if response.status_code in REDIRECT_STATUS_CODES and response.headers.get("Location"):
                target = urljoin(current, response.headers["Location"])
                if not same_site_url(target, url):
                    print("redirected to another site, not followed")
                    return ""
                current = target
                continue

            if response.ok:
                text = _read_limited(response, deadline)
                if text is not None:
                    print("pass")
                return text if text is not None else ""

            if response.status_code in RETRYABLE_STATUS_CODES:
                raise requests.exceptions.HTTPError(
                    f"temporary error, status code {response.status_code}", response=response
                )

            print("there was a problem, returned status code: ", response.status_code)
            return ""
        finally:
            response.close()

    print(f"more than {MAX_REDIRECTS} redirects, giving up")
    return ""


def _body_chunks(response):
    """The body in pieces, each handed over as soon as it arrives. iter_content waits until a whole chunk has
    arrived, so a server dribbling a few bytes at a time could keep one read going far past the deadline; read1 returns
    whatever one network read delivered (and still decodes gzip). Falls back to iter_content when read1 is missing
    (an older urllib3, or a stand-in response in a test)."""
    read1 = getattr(getattr(response, "raw", None), "read1", None)
    if read1 is None:
        yield from response.iter_content(chunk_size=CHUNK_BYTES)
        return
    while True:
        try:
            chunk = read1(CHUNK_BYTES, decode_content=True)
        except TypeError:
            yield from response.iter_content(chunk_size=CHUNK_BYTES)
            return
        if not chunk:
            return
        yield chunk


def _read_limited(response, deadline):
    """The body as text, read in chunks. None when it is bigger than MAX_PAGE_BYTES (printed). Raises
    requests.exceptions.Timeout when the whole fetch passes its deadline: a slow trickle of bytes never trips the
    per-read timeout, so the total time is watched here."""
    declared = response.headers.get("Content-Length")
    if declared and declared.isdigit() and int(declared) > MAX_PAGE_BYTES:
        print("page is larger than the allowed size, not read")
        return None

    chunks, total = [], 0
    for chunk in _body_chunks(response):
        total += len(chunk)
        if total > MAX_PAGE_BYTES:
            print("page is larger than the allowed size, stopped reading")
            return None
        chunks.append(chunk)
        if time.monotonic() > deadline:
            raise requests.exceptions.Timeout(f"fetch took longer than {FETCH_DEADLINE_SECONDS} seconds")

    # hand the bytes back to the response so .text decodes them exactly as it always did
    response._content = b"".join(chunks)
    response._content_consumed = True
    return response.text


# this is for testing the function
# html_txt = fetch_html("https://asurascans.com/")

# if html_txt:
#     with open("html_txt.txt", "w", encoding = "utf-8") as file:
#         file.write(html_txt)
#     print("data saved to html_txt sucessfully")
# else: 
#     print("cannot save data, no data fetched to save")


# -------------------------------------------------------------------------------------------------------------
# Sites on which fetching is working properly:
# SITES = [
#     {"site_name": "asurascans", "url": "https://asurascans.com/", "priority": "core", "mode": "html"},
#     {"site_name": "hivetoons", "url": "https://hivetoons.org/", "priority": "core", "mode": "html"},
#     {"site_name": "kunmanga", "url": "https://www.kunmanga.online/", "priority": "core", "mode": "html"},
#     {"site_name": "mgeko", "url": "https://www.mgeko.cc/jumbo/manga/", "priority": "secondary", "mode": "html_li_block"},
#     {
#         "site_name": "mangadex",
#         "url": "https://api.mangadex.org/chapter?includes[]=manga&order[publishAt]=desc&limit=32&offset=0",
#         "priority": "secondary",
#         "mode": "json",
#     },
#     {"site_name": "vortexscans", "url": "https://vortexscans.org/", "priority": "secondary", "mode": "html"},
# ]
# -------------------------------------------------------------------------------------------------------------