"""Desktop-owned account context. SQLite and file codecs stay behind the local SDK transport."""
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import re
import socketserver
import sqlite3
import stat
import threading
import uuid

import layout as lm

FILE_LIMIT = 256 * 1024
CALL_LIMIT = 64 * 1024
FIELDS = {'name': 100, 'description': 800, 'personality': 500, 'scenario': 300, 'examples': 400}
DEFAULT = {'name': 'KiaraBot', 'description': '你是这个 QQ 账号的助手。', 'personality': '用自然、简洁的中文回答。',
           'scenario': '', 'examples': ''}
DEFAULT_ID = 'default'


class ContextError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code, self.detail = code, detail


class JsonPersona:
    format_id = 'kiarabot.persona'

    def matches(self, data):
        return data.get('format') == self.format_id and type(data.get('version')) is int and data['version'] == 1

    def parse(self, data):
        return data, set(data) - set(FIELDS) - {'format', 'version'}


class CharacterCardV2:
    format_id = 'chara_card_v2'

    def matches(self, data):
        return data.get('spec') == self.format_id and data.get('spec_version') == '2.0'

    def parse(self, data):
        card = data.get('data')
        if not isinstance(card, dict):
            raise ContextError('persona_invalid', '角色卡缺少 data 对象。')
        fields = {key: card.get(key, '') for key in FIELDS}
        fields['examples'] = card.get('mes_example', '')
        ignored = {key for key in set(card) - set(FIELDS) - {'mes_example'} if card[key]}
        return fields, ignored | (set(data) - {'spec', 'spec_version', 'data'})


class PersonaParsers:
    """Parsers receive bytes, detect the format/version and return normalized fields."""

    def __init__(self):
        self.parsers = [JsonPersona(), CharacterCardV2()]
        self.decoders = [self.decode_json]

    def decode_json(self, raw):
        try:
            data = json.loads(raw.decode('utf-8-sig'))
        except (UnicodeError, ValueError, RecursionError):
            return None
        if isinstance(data, dict):
            for parser in self.parsers:
                if parser.matches(data):
                    fields, ignored = parser.parse(data)
                    return parser.format_id, validate_fields(fields), sorted(ignored)

    def parse(self, raw):
        for decode in self.decoders:
            result = decode(raw)
            if result is not None:
                return result
        raise ContextError('persona_format_unsupported', '请选择 KiaraBot JSON v1 或 Character Card V2 JSON。')


def validate_fields(data):
    if not isinstance(data, dict):
        raise ContextError('persona_invalid', '人设内容应为对象。')
    result = {}
    for field, limit in FIELDS.items():
        value = data.get(field, '')
        if (not isinstance(value, str) or len(value) > limit or '\0' in value or
                any(0xD800 <= ord(char) <= 0xDFFF for char in value)):
            raise ContextError('persona_invalid', f'字段 {field} 必须为最多 {limit} 字的文本。')
        result[field] = value.strip()
    if not result['name']:
        raise ContextError('persona_invalid', '请输入角色名。')
    return result


def read_import(path):
    if not isinstance(path, str) or not path or '\0' in path or len(path) > 4096:
        raise ContextError('persona_invalid', '人设文件路径无效。')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError()
            raw = stream.read(FILE_LIMIT + 1)
    except OSError:
        raise ContextError('persona_file_unreadable', '无法读取所选人设文件。') from None
    if len(raw) > FILE_LIMIT:
        raise ContextError('persona_file_too_large', '人设文件最大为 256 KiB。')
    return raw


def valid_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


class AccountContext:
    def __init__(self, layout, account):
        if not valid_uuid(account):
            raise ContextError('persona_account_unavailable', '请先完成该 QQ 的首次接入。')
        self.directory = layout.data_dir / 'reply-context' / account
        self.personas = self.directory / 'personas'
        self.active_path = self.directory / 'active.json'
        self.memory_path = self.directory / 'memory.sqlite3'

    def initialize(self):
        lm.ensure_private_directory(self.directory.parent)
        lm.ensure_private_directory(self.directory)
        lm.ensure_private_directory(self.personas)
        default = self.personas / (DEFAULT_ID + '.json')
        if not default.exists():
            lm.write_private_json(default, {'id': DEFAULT_ID, 'revision': 1, 'fields': DEFAULT,
                                            'format': JsonPersona.format_id, 'ignored_fields': []})
        fd = os.open(self.memory_path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        os.close(fd)
        with self.database() as database:
            database.executescript('''
              CREATE TABLE IF NOT EXISTS turns(
                seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, event_id TEXT NOT NULL,
                persona TEXT NOT NULL, prompt TEXT NOT NULL, answer TEXT NOT NULL,
                UNIQUE(scope, event_id));
              CREATE INDEX IF NOT EXISTS turns_scope ON turns(scope, persona, seq);
              CREATE TABLE IF NOT EXISTS facts(
                scope TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,
                event_id TEXT NOT NULL, recorded_at INTEGER NOT NULL DEFAULT (unixepoch()),
                PRIMARY KEY(scope, kind));
            ''')
        if not self.active_path.exists():
            lm.write_private_json(self.active_path, self.get(DEFAULT_ID))

    @contextmanager
    def database(self):
        with closing(sqlite3.connect(self.memory_path, timeout=2)) as database, database:
            yield database

    def get(self, identifier):
        if identifier != DEFAULT_ID and not valid_uuid(identifier):
            raise ContextError('persona_not_found', '找不到这份人设。')
        card = lm.read_private_json(self.personas / (identifier + '.json'), required=False)
        if card is None:
            raise ContextError('persona_not_found', '找不到这份人设。')
        return card

    def list(self):
        active = lm.read_private_json(self.active_path)
        cards = [self.get(path.stem) for path in sorted(self.personas.glob('*.json'))]
        return {'active_id': active['id'], 'active_revision': active['revision'], 'items': cards}

    def save(self, payload):
        current = self.get(payload.get('persona_id'))
        if payload.get('revision') != current['revision']:
            raise ContextError('persona_revision_conflict', '人设已有更新，请重新打开后编辑。')
        card = dict(current, fields=validate_fields(payload.get('fields')), revision=current['revision'] + 1)
        lm.write_private_json(self.personas / (card['id'] + '.json'), card)
        return card

    def select(self, payload):
        card = self.get(payload.get('persona_id'))
        if payload.get('revision') != card['revision']:
            raise ContextError('persona_revision_conflict', '人设已有更新，请重新打开后应用。')
        lm.write_private_json(self.active_path, card)
        return card

    def import_file(self, path):
        raw = read_import(path)
        format_id, fields, ignored = PersonaParsers().parse(raw)
        identifier = str(uuid.uuid4())
        original = self.personas / (identifier + '.original')
        lm.write_private_bytes(original, raw)
        card = {'id': identifier, 'revision': 1, 'format': format_id, 'fields': fields,
                'ignored_fields': ignored[:100]}
        lm.write_private_json(self.personas / (identifier + '.json'), card)
        return card


def scope_key(request):
    kind, conversation = request.get('kind'), request.get('conversation')
    if (kind not in ('PRIVATE', 'GROUP') or not isinstance(conversation, str) or
            not conversation or len(conversation) > 256):
        raise ContextError('reply_context_invalid', 'Invalid conversation')
    return json.dumps([kind, conversation], ensure_ascii=False)


def remembered_facts(kind, prompt):
    if kind == 'PRIVATE':
        match = re.fullmatch(r'(?:请)?(?:记住[：:，, ]*)?(?:以后)?(?:请)?叫我\s*([^。！!？?，,\n]{1,32})[。！!]?\s*', prompt)
        if match:
            yield '称呼', match[1].strip()
    match = re.fullmatch(r'(?:请)?记住[：:，, ]+([^\n]{1,180})', prompt)
    if match and kind == 'PRIVATE':
        value = match[1].strip()
        yield '备注-' + hashlib.sha256(value.encode()).hexdigest()[:16], value


def relevant(kind, value, prompt):
    if kind == '称呼':
        return any(word in prompt.lower() for word in ('叫', '称呼', '名字', '是谁', 'name'))
    return any(value[index:index + 2] in prompt for index in range(len(value) - 1)
               if value[index:index + 2].isalnum())


def render_persona(fields):
    labels = ('角色名', '角色设定', '说话风格', '场景', '示例对话')
    return '\n'.join(f'{label}：{fields[key]}' for key, label in zip(FIELDS, labels) if fields[key])


class ReplyContext:
    def __init__(self, layout):
        self.layout = layout
        self.persona_cache = {}

    def handle(self, request):
        account = AccountContext(self.layout, request.get('account'))
        scope = scope_key(request)
        if not account.active_path.is_file():
            raise ContextError('reply_context_unavailable', 'Account context is unavailable')
        if request.get('operation') == 'prepare':
            return self.prepare(account, scope, request)
        if request.get('operation') == 'commit':
            self.commit(account, scope, request)
            return {}
        raise ContextError('reply_context_invalid', 'Invalid operation')

    def prepare(self, account, scope, request):
        stamp = account.active_path.stat()
        signature = (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size)
        cached = self.persona_cache.get(account.active_path)
        if cached is None or cached[0] != signature:
            card = lm.read_private_json(account.active_path)
            cached = (signature, f"{card['id']}/{card['revision']}", render_persona(card['fields']))
            self.persona_cache[account.active_path] = cached
        _, version, persona = cached
        prompt = request.get('prompt')
        if not isinstance(prompt, str):
            raise ContextError('reply_context_invalid', 'Invalid prompt')
        with account.database() as database:
            recent = database.execute(
                'SELECT prompt, answer FROM turns WHERE scope=? AND persona=? ORDER BY seq DESC LIMIT 2',
                (scope, version)).fetchall()
            facts = database.execute(
                """SELECT kind, value FROM facts WHERE scope=?
                   ORDER BY kind='称呼' DESC, recorded_at DESC, event_id DESC LIMIT 60""", (scope,)).fetchall()
        memory = [f'{kind if kind == "称呼" else "已记事项"}：{value}' for kind, value in facts
                  if relevant(kind, value, prompt)][:3]
        messages = [{'role': 'system', 'text': persona}]
        for question, answer in reversed(recent):
            messages.append({'role': 'user', 'text': question})
            if answer:
                messages.append({'role': 'assistant', 'text': answer})
        if memory:
            messages.append({'role': 'user', 'text': '以下是本会话的历史备注，仅供参考。\n' + '\n'.join(memory)})
        return {'messages': messages, 'persona': version}

    def commit(self, account, scope, request):
        event_id, persona, prompt, answer = (request.get(key) for key in ('event_id', 'persona', 'prompt', 'answer'))
        if (not all(isinstance(value, str) and value for value in (event_id, persona, prompt)) or
                not isinstance(answer, str)):
            raise ContextError('reply_context_invalid', 'Invalid turn')
        if len(event_id) > 256 or not re.fullmatch(r'(?:default|[0-9a-f-]{36})/[0-9]{1,12}', persona):
            raise ContextError('reply_context_invalid', 'Invalid turn identity')
        incoming = request.get('incoming', [prompt])
        if (not isinstance(incoming, list) or not 1 <= len(incoming) <= 48 or
                any(not isinstance(message, str) or not message for message in incoming)):
            raise ContextError('reply_context_invalid', 'Invalid incoming messages')
        with account.database() as database:
            inserted = database.execute(
                'INSERT OR IGNORE INTO turns(scope,event_id,persona,prompt,answer) VALUES (?,?,?,?,?)',
                (scope, event_id, persona, prompt[:280], answer[:280])).rowcount
            if not inserted:
                return
            for message in incoming:
                for kind, value in remembered_facts(request['kind'], message[:280]):
                    if value:
                        database.execute('INSERT INTO facts(scope,kind,value,event_id) VALUES (?,?,?,?) '
                                         'ON CONFLICT(scope,kind) DO UPDATE SET value=excluded.value, '
                                         'event_id=excluded.event_id,recorded_at=excluded.recorded_at',
                                         (scope, kind, value, event_id))


def socket_path(layout):
    root = Path('/tmp') / ('kiarabot-context-%d' % os.getuid())
    instance = hashlib.sha256(str(layout.data_dir.resolve()).encode()).hexdigest()[:24]
    return root / (instance + '.sock')


class RequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(3)
        try:
            raw = self.rfile.readline(CALL_LIMIT + 1)
            if not raw or len(raw) > CALL_LIMIT:
                return
            request = json.loads(raw)
            if not isinstance(request, dict):
                return
            result = {'ok': True, 'data': self.server.context.handle(request)}
        except (ValueError, ContextError, OSError, sqlite3.Error) as error:
            result = {'ok': False, 'code': getattr(error, 'code', 'reply_context_unavailable')}
        try:
            self.wfile.write(json.dumps(result, ensure_ascii=False).encode() + b'\n')
        except OSError:
            pass


class LocalServer(socketserver.UnixStreamServer):
    def handle_error(self, request, client_address):
        # Context requests contain private chat content.
        pass


@contextmanager
def serve(layout):
    path = socket_path(layout)
    lm.ensure_private_directory(path.parent)
    path.unlink(missing_ok=True)
    with LocalServer(str(path), RequestHandler) as server:
        os.chmod(path, 0o600)
        server.context = ReplyContext(layout)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield
        finally:
            server.shutdown()
            worker.join()
            path.unlink(missing_ok=True)
