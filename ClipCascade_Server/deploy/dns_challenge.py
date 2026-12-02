#!/usr/bin/env python3
"""Authorize this host's certificate using the DNS credentials already on Pi."""
import json
import os
import subprocess
import sys
import time

REMOTE = r'''
import json, sys, urllib.request
from pathlib import Path
request = json.load(sys.stdin)
assert request['domain'] == 'clipcascade.presley.nz'
values = dict(line.split('=', 1) for line in Path('/etc/caddy/porkbun.env').read_text().splitlines() if '=' in line and not line.startswith('#'))
def api(path, body):
    body.update(apikey=values['PORKBUN_API_KEY'], secretapikey=values['PORKBUN_SECRET_API_KEY'])
    req = urllib.request.Request('https://api.porkbun.com/api/json/v3/' + path, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as response:
        result = json.load(response)
    if result.get('status') != 'SUCCESS':
        raise RuntimeError('DNS provider rejected certificate challenge')
    return result
if request['action'] == 'auth':
    print(api('dns/create/presley.nz', {'name': '_acme-challenge.clipcascade', 'type': 'TXT', 'content': request['validation'], 'ttl': '600'})['id'])
else:
    record_id = request['record_id']
    assert str(record_id).isdigit()
    record = api('dns/retrieve/presley.nz/' + str(record_id), {})['records'][0]
    assert record['name'] == '_acme-challenge.clipcascade.presley.nz' and record['type'] == 'TXT' and record['content'] == request['validation']
    api('dns/delete/presley.nz/' + str(record_id), {})
'''


def main():
    action = sys.argv[1]
    assert action in ('auth', 'cleanup')
    request = {'action': action, 'domain': os.environ['CERTBOT_DOMAIN'],
               'validation': os.environ['CERTBOT_VALIDATION']}
    if action == 'cleanup':
        request['record_id'] = os.environ['CERTBOT_AUTH_OUTPUT'].strip()
    result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                             'pi', 'sudo', 'python3', '-c', __import__('shlex').quote(REMOTE)],
                            input=json.dumps(request), capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError('Certificate DNS challenge failed on Pi')
    if action == 'auth':
        record_id = result.stdout.strip()
        assert record_id.isdigit()
        print(record_id, flush=True)
        time.sleep(60)  # Allow authoritative DNS to publish the new TXT record.


if __name__ == '__main__':
    main()
