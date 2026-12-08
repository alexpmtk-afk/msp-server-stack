"""Exact, text-only changes for three installed MSP handlers.

This module has no network, sender, database, service or installation side effects.
The handlers are deployed outside this repository; publish only the scoped diff,
not their unrelated private deployment sources or live state.
"""
import ast
import hashlib

POLICY = 'MSP_GROUP_NAMELESS_GREETING_V1_20261203'
CHANGES = {
    'sig013-live.py': {
        'relative_target': 'sig013-live/live.py',
        'before_sha256': '152931247f7bc28187d87cee14ae4640282f23986acd6385993060c43ed731ea',
        'replacements': [(
            "text=(f'<a href=\"tg://user?id={q.from_user.id}\">{html.escape(q.from_user.first_name or \"Ответственный\")}</a>, '\n"
            "                      'какие SKU добавить в исключения?\\n\\n'",
            "text=(f'<a href=\"tg://user?id={q.from_user.id}\">Привет!</a> Какие SKU добавить в исключения?\\n\\n'",
        )],
    },
    'sig032-workflow.py': {
        'relative_target': 'sig032-manager/workflow.py',
        'before_sha256': 'c8a4cf56d68022f3d3d1dd08e6c64c6b290b0b63accf588bbae7c6e5e278473b',
        'replacements': [
            ('Алина, привет! По этим артикулам', 'Привет! По этим артикулам'),
            ('Алина, какие действия планируешь по ', 'Привет! Какие действия планируешь по '),
            ('Алина, какая сейчас ситуация с обращением по ', 'Привет! Какая сейчас ситуация с обращением по '),
        ],
    },
    'review-worker.py': {
        'relative_target': 'review-complaints/worker.py',
        'before_sha256': '7026da8ddca5b6a221e16f31cf44127b41c28e0f71f4dda6328c0c9a970b8833',
        'replacements': [('Стас, привет.\\nЗа вчера ', 'Привет!\\nЗа вчера ')],
    },
}

ACTIVATION_CHANGES = {
    'sig013-plugin.py': {
        'relative_target': '.hermes/plugins/msp-sig013-live/__init__.py',
        'before_sha256': '01cc890ebea3b16f5099ae546cf0d2526285445457c41a903b30348102619e16',
        'replacements': [
            ('def wire_sig013_live_polling_v1(', 'def wire_sig013_live_nameless_greeting_v1('),
            ("ctx.register_platform_handler('telegram',wire_sig013_live_polling_v1)", "ctx.register_platform_handler('telegram',wire_sig013_live_nameless_greeting_v1)"),
        ],
    },
    'sig032-plugin.py': {
        'relative_target': '.hermes/plugins/msp-sig032-manager/__init__.py',
        'before_sha256': 'e8d86862106cb3f55219a81e037db5619a9ff6f18e8156ef4e7257c8b17f6ebc',
        'replacements': [
            ('def wire_sig032_manager_polling_v1(', 'def wire_sig032_manager_nameless_greeting_v1('),
            ("ctx.register_platform_handler('telegram',wire_sig032_manager_polling_v1)", "ctx.register_platform_handler('telegram',wire_sig032_manager_nameless_greeting_v1)"),
        ],
    },
}


def transform(name, source, *, check_hash=True):
    """Return a syntax-checked candidate; reject drift instead of guessing."""
    change = (CHANGES | ACTIVATION_CHANGES)[name]
    if check_hash and hashlib.sha256(source.encode()).hexdigest() != change['before_sha256']:
        raise ValueError('Source drift: ' + name)
    for old, new in change['replacements']:
        if source.count(old) != 1:
            raise ValueError('Expected exactly one greeting: ' + name)
        source = source.replace(old, new, 1)
    ast.parse(source)
    return source
