import time
import requests
from datetime import datetime

# Transient failures (network errors, 5xx responses) are retried with exponential
# backoff before being handed back to the caller.
MAX_TRANSIENT_RETRIES = 4
BACKOFF_BASE_SECONDS = 2


class GitHubAPIError(Exception):
    """Raised when a GitHub API request fails in a way we can't safely recover from."""


def _backoff_seconds(attempt):
    """Exponential backoff: 2s, 4s, 8s, 16s..."""
    return BACKOFF_BASE_SECONDS * (2 ** attempt)


def github_get(url, headers, max_retries=MAX_TRANSIENT_RETRIES, **kwargs):
    """Make a GitHub API GET request, waiting automatically when rate limits are hit.

    Handles both primary rate limits (x-ratelimit-reset header) and secondary
    rate limits (retry-after header) by sleeping until the reset time before
    retrying the request.

    Transient failures - connection errors, timeouts, and 5xx responses - are
    retried up to max_retries times with exponential backoff. Rate limit waits
    do not count against that budget. If the retries are exhausted, the last
    response is returned (or the last exception re-raised) so the caller can
    decide how to fail.
    """
    attempt = 0

    while True:
        try:
            response = requests.get(url, headers=headers, **kwargs)
        except requests.RequestException as exc:
            if attempt >= max_retries:
                raise GitHubAPIError(f"Request to {url} failed after {max_retries} retries: {exc}") from exc
            wait_seconds = _backoff_seconds(attempt)
            attempt += 1
            print(f"\n[Transient Error] {type(exc).__name__}: {exc}. "
                  f"Retrying in {wait_seconds}s (attempt {attempt}/{max_retries})...")
            time.sleep(wait_seconds)
            continue

        if response.status_code in (403, 429):
            retry_after = response.headers.get('retry-after')
            reset_time = response.headers.get('x-ratelimit-reset')
            remaining = response.headers.get('x-ratelimit-remaining')

            # Secondary rate limit: retry-after header is present
            if retry_after:
                wait_seconds = int(retry_after) + 1
                resume_at = datetime.fromtimestamp(time.time() + wait_seconds).strftime('%H:%M:%S')
                print(f"\n[Rate Limited] Secondary rate limit hit. Waiting {wait_seconds}s (resumes ~{resume_at})...")
                time.sleep(wait_seconds)
                continue

            # Primary rate limit: quota exhausted
            if reset_time and remaining == '0':
                wait_seconds = max(1, int(reset_time) - int(time.time()) + 1)
                resume_at = datetime.fromtimestamp(int(reset_time)).strftime('%H:%M:%S')
                print(f"\n[Rate Limited] Primary rate limit hit. Waiting {wait_seconds}s until {resume_at}...")
                time.sleep(wait_seconds)
                continue

            # Non-rate-limit 403 — return as-is so callers can handle it
            return response

        # Server-side hiccups are usually transient; give them a few chances.
        if response.status_code >= 500 and attempt < max_retries:
            wait_seconds = _backoff_seconds(attempt)
            attempt += 1
            print(f"\n[Transient Error] {response.status_code} from GitHub. "
                  f"Retrying in {wait_seconds}s (attempt {attempt}/{max_retries})...")
            time.sleep(wait_seconds)
            continue

        return response
