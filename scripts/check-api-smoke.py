#!/usr/bin/env python3
"""Exercise one read-only API route using anonymous and approved bearer access."""
import os
import re
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def status(url, token=None):
    headers = {'Authorization': f'Bearer {token}'} if token else {}
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers, method='GET'), timeout=15) as response:
            return response.status
    except HTTPError as error:
        error.close()
        return error.code


def verify(url, token, fetch=status):
    denied = fetch(url)
    if denied not in (401, 403):
        raise RuntimeError(f'Anonymous request returned {denied}, expected 401 or 403')
    accepted = fetch(url, token)
    if not 200 <= accepted < 300:
        raise RuntimeError(f'Authenticated request returned {accepted}, expected 2xx')


def main():
    api = os.environ['API_GATEWAY_ID']
    region = os.environ['AWS_REGION']
    stage = os.environ['API_STAGE']
    path = os.environ['API_SMOKE_PATH']
    token = os.environ['API_SMOKE_TOKEN']
    if not (re.fullmatch(r'[a-z0-9]+', api) and re.fullmatch(r'[a-z]{2}(-[a-z]+)+-\d+', region)
            and re.fullmatch(r'[A-Za-z0-9_-]+', stage) and re.fullmatch(r'/[A-Za-z0-9/_-]+', path)
            and token and '\n' not in token and '\r' not in token):
        raise RuntimeError('Invalid exact API target, read-only path or bearer credential')
    url = f'https://{api}.execute-api.{region}.amazonaws.com/{stage}{path}'
    verify(url, token)
    print('Anonymous denial and authenticated read verified')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, RuntimeError, OSError) as error:
        print(f'API smoke check failed: {error}', file=sys.stderr)
        sys.exit(1)
