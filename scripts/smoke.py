"""Check the running Docker stack from the outside: wait for the stream to drain, then assert on what the API reports.

  python scripts/smoke.py [base_url] [expected_claims]
"""
import json
import sys
import time
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8088'
EXPECTED = int(sys.argv[2]) if len(sys.argv) > 2 else 0


def call(path, body=None):
    request = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body else None,
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def wait_until_drained(timeout=300):
    """The stream is done when the claim count reaches the expected total (or stops moving)."""
    deadline, last, steady = time.time() + timeout, -1, 0
    while time.time() < deadline:
        try:
            claims = call('/api/stats')['stats']['claims']
        except Exception as problem:       # the API may still be starting
            print('waiting for the API:', problem)
            time.sleep(3)
            continue
        if EXPECTED and claims >= EXPECTED:
            return claims
        steady = steady + 1 if claims == last and claims > 0 else 0
        if not EXPECTED and steady >= 5:
            return claims
        last = claims
        print('claims processed so far:', claims)
        time.sleep(2)
    raise SystemExit(f'stream did not drain in {timeout}s (last count {last})')


claims = wait_until_drained()
body = call('/api/stats')
stats, quality = body['stats'], body['quality']
print(json.dumps(body, indent=1))
problems = []
if EXPECTED and stats['claims'] != EXPECTED:
    problems.append(f"expected exactly {EXPECTED} claims, found {stats['claims']} (lost or double-counted)")
if stats['dead_letters'] < 1:
    problems.append('no dead letters: broken messages were not set aside')
if (quality['link_precision'] or 0) < 0.98:
    problems.append(f"link precision {quality['link_precision']} is below 0.98")
if not 0.35 <= (quality['link_recall'] or 0) <= 0.8:
    problems.append(f"automatic link recall {quality['link_recall']} is outside the expected 0.35-0.8")
if (quality['fraud_recall'] or 0) < 0.6:
    problems.append(f"fraud recall {quality['fraud_recall']} is below 0.6")
queue = call('/api/review?limit=5')['items']
if not queue:
    problems.append('the review queue is empty')
else:
    answer = call(f"/api/review/{queue[0]['review_id']}", {'decision': 'different'})
    if answer.get('decision') != 'different':
        problems.append(f'review decision was not recorded: {answer}')
if not call('/api/fraud')['flags']:
    problems.append('no fraud flags')
if problems:
    raise SystemExit('SMOKE TEST FAILED\n- ' + '\n- '.join(problems))
print(f'SMOKE TEST PASSED: {claims} claims through Redpanda and PostgreSQL')
