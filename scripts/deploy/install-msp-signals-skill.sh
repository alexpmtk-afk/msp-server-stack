#!/usr/bin/env bash
set -euo pipefail

# Install a new, self-contained Hermes skill without touching other skills,
# the Telegram Gateway, notifier, timers, archive, credentials or sessions.
mode=install
if [[ "${1:-}" == '--check' ]]; then mode=check; shift; fi
if [[ "$#" -ne 1 ]]; then
  echo 'usage: install-msp-signals-skill.sh [--check] /opt/mcp/projects/msp-server-stack' >&2
  exit 2
fi
if [[ "$(id -un)" != hermes ]]; then echo 'STOP: installer requires hermes user' >&2; exit 1; fi
ROOT="$(readlink -f "$1")"
[[ "$ROOT" == '/opt/mcp/projects/msp-server-stack' ]] || { echo 'STOP: noncanonical source path'; exit 1; }
BASE=/home/hermes/.hermes/skills/productivity
TARGET="$BASE/msp-signals"
[[ -d "$BASE" && -w "$BASE" ]] || { echo 'STOP: skill base inaccessible'; exit 1; }
SKILL="$ROOT/apps/hermes/msp_signals_skill/SKILL.md"
REFS="$ROOT/apps/hermes/msp_signals_skill/references"
SCRIPTS="$ROOT/apps/hermes/msp_signals_skill/scripts"
RULES="$ROOT/docs/signals/REVIEWED_RULES_2026-10-05.md"
SIM="$ROOT/docs/signals/SIMULATED_NOTIFICATIONS.md"
STOCK="$ROOT/docs/signals/stock-shortage.md"
# Every additive read phase must ship with the same reviewed guide.
for stem in PERSISTENT_READ_TRANSPORT READ_THROUGHPUT INITIAL_READ_REUSE COMPANY_READ_REUSE; do
  [[ -r "$ROOT/docs/signals/SIG015_$stem.md" ]] || { echo 'STOP: missing SIG015 read-optimization guide'; exit 1; }
done
ADS="$ROOT/apps/hermes/msp_signals_skill/references/advertising-campaign-pause.md"
for f in "$SKILL" "$RULES" "$SIM" "$STOCK" "$ADS" "$SCRIPTS/check_sig015_release.py" "$ROOT/docs/signals/SIG015_DAILY_RESULT_REUSE.md" "$ROOT/docs/signals/SIG015_SHARED_FBS_BALANCE.md" "$ROOT/docs/signals/SIG015_ZERO_STOCK_CARDS.md"; do
  [[ -f "$f" && -r "$f" ]] || { echo 'STOP: missing skill/reference source'; exit 1; }
done
python3 - "$SKILL" "$RULES" "$SIM" "$REFS" <<'PY'
import pathlib,re,sys
skill,rules,sim=(pathlib.Path(x).read_text(encoding='utf-8') for x in sys.argv[1:4])
refs=pathlib.Path(sys.argv[4])
assert skill.startswith('---\nname: msp-signals\n')
assert 'references/reviewed-rules.md' in skill
assert 'SIG015_DAILY_IDENTICAL_RESULT_REUSE_V1_20261201' in skill
assert 'SIG015_LIVE_AUTOMATION_V1_20261120' in rules
for name in re.findall(r'(?<![/\w-])references/([\w.-]+\.md)',skill):
    assert (refs/name).is_file(), f'unresolved skill reference: {name}'
for path in refs.rglob('*'):
    assert not path.is_symlink(), f'reference symlink forbidden: {path}'
assert rules==(refs/'reviewed-rules.md').read_text(encoding='utf-8')
assert sim==(refs/'simulated-notifications.md').read_text(encoding='utf-8')
print('SKILL_SEMANTICS=PASS')
PY
python3 "$SCRIPTS/check_sig015_release.py" --root "$ROOT" --contracts-only
if [[ "$mode" == check ]]; then echo 'MSP_SIGNALS_SKILL_PREFLIGHT=PASS'; exit 0; fi
[[ ! -e "$TARGET" && ! -L "$TARGET" ]] || { echo 'STOP: existing msp-signals skill requires separate review'; exit 1; }
TEMP="$(mktemp -d "$BASE/.msp-signals.install.XXXXXX")"
trap 'rm -rf "$TEMP"' EXIT
install -m 0644 "$SKILL" "$TEMP/SKILL.md"
# Preserve the complete reviewed bundle, including all SIG015 additions.
cp -R "$REFS" "$TEMP/references"
install -m 0644 "$STOCK" "$TEMP/references/stock-shortage.md"
install -d "$TEMP/scripts"
install -m 0644 "$SCRIPTS"/*.py "$TEMP/scripts/"
install -m 0644 "$ADS" "$TEMP/references/advertising-campaign-pause.md"
COMMIT="$(git -C "$ROOT" rev-parse HEAD)"
python3 - "$TEMP/references/deployment.json" "$COMMIT" <<'PY'
import datetime,hashlib,json,pathlib,sys
p=pathlib.Path(sys.argv[1]);bundle=p.parent.parent
meta={
  'canonical_repository':'alexpmtk-afk/msp-server-stack',
  'canonical_commit':sys.argv[2],
  'deployed_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
  'contains_secrets':False,
  'skill':'msp-signals',
  'file_sha256':{str(f.relative_to(bundle)):hashlib.sha256(f.read_bytes()).hexdigest()
                 for f in sorted(bundle.rglob('*')) if f.is_file() and f != p},
}
p.write_text(json.dumps(meta,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
p.chmod(0o644)
PY
[[ ! -e "$TARGET" && ! -L "$TARGET" ]] || { echo 'STOP: skill added concurrently'; exit 1; }
mv "$TEMP" "$TARGET"
trap - EXIT
echo 'MSP_SIGNALS_SKILL_INSTALLED=PASS'
echo "installed_path=$TARGET"
echo "canonical_commit=$COMMIT"
