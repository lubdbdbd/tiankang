#!/usr/bin/env python3
"""Verify one real portrait in a disposable world with the service's permissions."""

import argparse
import base64
import hashlib
from io import BytesIO
import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from auth import COOKIE
from game_portraits import PortraitService
from game_image_browser import CHAT_URL
from server import make_server


ACTOR = 'npc-portrait-acceptance'


def accept(root, work, generator=None):
    from PIL import Image
    receipt=None
    if generator is None:
        receipt=json.loads(Path(__file__).with_name('chat-image-receipt.json').read_text(encoding='utf-8'))
        source=Path(__file__).with_name('chat-image-fixture.png').read_bytes()
        if (receipt.get('passed') is not True or receipt.get('browserPipelineAccepted') is not True
                or receipt.get('chatUrl')!=CHAT_URL or hashlib.sha256(source).hexdigest()!=receipt.get('sourceSha256')):
            raise RuntimeError('Missing verified fixed-chat image receipt')
    description=(receipt or {}).get('actor',{}).get('description',
        '1936年，天康城的中国男性报社校对员，38岁，清瘦，短发，戴细圆框眼镜，穿朴素深色中山装。')
    name=(receipt or {}).get('actor',{}).get('name','陈世衡')
    work = Path(work).resolve()
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    server = make_server(root, 0, database=work / 'accounts.sqlite3',
                         game_database=work / 'game.sqlite3', game_worker=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        credentials = {'username': '陆白', 'password': 'temporary-portrait-acceptance-20261022'}
        # A failed deployment can resume its private fixture without buying another image.
        def account(payload, address):
            with server.accounts.connect() as db:
                exists = db.execute('SELECT 1 FROM users WHERE username_key=?', (payload['username'].casefold(),)).fetchone()
            return (server.accounts.login if exists else server.accounts.register)(payload, address)
        owner, token = account(credentials, 'portrait-acceptance-owner')
        stranger, stranger_token = account(
            {'username': '照片验收访客', 'password': 'temporary-portrait-acceptance-20261022'}, 'portrait-acceptance-stranger')
        game = server.game
        with game.connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES ('daily_budget','200000000')")
            db.execute("UPDATE actors SET active=0 WHERE id!=?", (ACTOR,))
            db.execute('''INSERT OR IGNORE INTO actors(id,name,description,active,visibility)
                VALUES (?,?,?,1,'public')''', (ACTOR, name,description))
            game._queue_npc_portrait(db, ACTOR)
        service = PortraitService(game, generator=generator)
        if receipt:
            client='portrait-acceptance-browser-20261026'
            claimed=game.image_browser_poll(owner,{'clientId':client,'chatUrl':CHAT_URL,'canClaim':True})['job']
            if claimed:
                binding={'clientId':client,'chatUrl':CHAT_URL,'jobId':claimed['id'],'lease':claimed['lease'],
                         'messageId':'cached-receipt-'+receipt['sourceSha256']}
                game.image_browser_sent(owner,binding)
                game.image_browser_complete(owner,dict(binding,photo='data:image/png;base64,'+base64.b64encode(source).decode('ascii')))
        else:
            service.run_once()
        with game.connect() as db:
            row = db.execute('SELECT * FROM npc_portrait_jobs WHERE actor_id=?', (ACTOR,)).fetchone()
            actor = db.execute('SELECT * FROM actors WHERE id=?', (ACTOR,)).fetchone()
            calls = [dict(item) for item in db.execute('SELECT state,cost,model FROM npc_portrait_calls')]
            if not row or row['state'] != 'ready' or not row['photo']:
                raise RuntimeError('Portrait service did not complete its isolated image')
            photo = bytes(row['photo'])
            digest = hashlib.sha256(photo).hexdigest()
            if row['sha256'] != digest:
                raise RuntimeError('Generated portrait integrity mismatch')
            if len(calls) != 1 or calls[0]['state'] != 'settled' or calls[0]['cost'] != service.generator.cost:
                raise RuntimeError('Portrait charge or call count mismatch')
            lifecycle = game._game_status(db)
            if lifecycle['started']:
                raise RuntimeError('Isolated portrait check unexpectedly started a game')
            if any(db.execute('SELECT COUNT(*) FROM ' + name).fetchone()[0] for name in ('tasks', 'events', 'news', 'model_calls')):
                raise RuntimeError('Isolated portrait check unexpectedly advanced the world')
            public = game.actor_public(actor)
            if public['portraitState'] != 'ready' or not public['portraitUrl']:
                raise RuntimeError('Generated portrait is absent from the actor response')
        with Image.open(BytesIO(photo)) as image:
            if image.format != 'PNG' or image.mode != 'L' or min(image.size) < 256 or max(image.size) > 1600:
                raise RuntimeError('Generated portrait failed grayscale PNG validation')
            dimensions = list(image.size)
        if service.run_once():
            raise RuntimeError('Portrait service repeated a completed image job')
        with game.connect() as db:
            if db.execute('SELECT COUNT(*) FROM npc_portrait_calls').fetchone()[0] != 1:
                raise RuntimeError('Portrait reuse created another charge')
        url = 'http://127.0.0.1:%d%s' % (server.server_port, public['portraitUrl'])
        for candidate, expected in ((None, 401), (stranger_token, 404)):
            headers = {'Cookie': COOKIE + '=' + candidate} if candidate else {}
            try:
                with urlopen(Request(url, headers=headers), timeout=10):
                    raise RuntimeError('Portrait authorization unexpectedly allowed access')
            except HTTPError as error:
                if error.code != expected:
                    raise RuntimeError('Portrait authorization returned an unexpected status') from None
        with urlopen(Request(url, headers={'Cookie': COOKIE + '=' + token}), timeout=10) as response:
            if response.status != 200 or response.headers.get_content_type() != 'image/png' or response.read() != photo:
                raise RuntimeError('Authorized portrait response differs from the stored image')
        (work / 'portrait.png').write_bytes(photo)
        result = {'passed': True, 'model': service.generator.model, 'sha256': digest,
                  'bytes': len(photo), 'format': 'PNG', 'mode': 'L', 'dimensions': dimensions,
                  'providerCalls': 0 if receipt else 1, 'costCny': calls[0]['cost'] / 1000000.0,
                  'completedJobReused': True, 'anonymousStatus': 401, 'unrelatedUserStatus': 404,
                  'authorizedStatus': 200, 'gameStarted': False, 'worldAdvanceCalls': 0}
        if receipt:
            result.update(imageSource='chat_browser',browserReceiptReused=True,
                sourceReceipt={'chatUrl':CHAT_URL,'sourceJobId':receipt['jobId'],'sourceSha256':receipt['sourceSha256']})
        (work / 'portrait-acceptance.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return result
    finally:
        server.shutdown()
        server.game_service.stop()
        server.server_close()
        thread.join(timeout=3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    if args.work.is_symlink():
        parser.error('Portrait acceptance work directory cannot be a symlink')
    result = accept(args.root, args.work)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
