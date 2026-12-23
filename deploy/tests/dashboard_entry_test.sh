#!/usr/bin/env bash
# inbox-core's entry in Chatwoot's Settings list: what the seeds write into the
# DASHBOARD_SCRIPTS installation setting (deploy/chatwoot/seed_common.rb, DashboardEntry), with
# Chatwoot's InstallationConfig replaced by a stand-in, and the script that results, run in
# jsdom against markup copied from Chatwoot v4.20.3 (dashboard_entry_dom.mjs). The real
# Chatwoot is checked by tests/demo_e2e/test_17_settings_entry.py and hosted_e2e.sh.
#
#   ./deploy/tests/dashboard_entry_test.sh
#
# Needs Docker (the ruby:3.3-alpine image), node 20 or newer and npm with network access for jsdom.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
chatwoot=$(cd "$here/../chatwoot" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

cat > "$work/merge.rb" <<'RUBY'
require 'json'

class InstallationConfig
  STORE = {}
  attr_accessor :name, :value, :locked

  def self.find_or_initialize_by(name:)
    STORE[name] ||= new.tap { |config| config.name = name }
  end

  def new_record?; true; end
  def save!; end
end
module GlobalConfig
  CLEARED = [0]
  def self.clear_cache; CLEARED[0] += 1; end
end
eval(File.read('/chatwoot/seed_common.rb'))

def stored; InstallationConfig::STORE.fetch('DASHBOARD_SCRIPTS').value; end
def check(name, ok)
  puts "#{ok ? 'ok  ' : 'FAIL'} #{name}"
  exit 1 unless ok
end

DashboardEntry.set(3, 'https://bot.example/tab?console=1')
DashboardEntry.set(5, 'https://other.example/tab?console=1')
check('both accounts are in one script', DashboardEntry.stored(stored) == { '3' => 'https://bot.example/tab?console=1', '5' => 'https://other.example/tab?console=1' })
check('it is one script element', stored.start_with?("<script>\n") && stored.end_with?('</script>') && stored.scan('<script').size == 1)
check("the cache is cleared at each write", GlobalConfig::CLEARED[0] == 2)
File.write('/work/script.html', stored)

DashboardEntry.set(3, 'https://bot2.example/tab?console=1')
check('a seed again replaces that account only', DashboardEntry.stored(stored) == { '3' => 'https://bot2.example/tab?console=1', '5' => 'https://other.example/tab?console=1' })
DashboardEntry.set(3, nil)
check('an account taken out leaves the other', DashboardEntry.stored(stored) == { '5' => 'https://other.example/tab?console=1' })
DashboardEntry.set(5, '')
check('the last one out leaves no script at all', stored == '')
DashboardEntry.set(7, nil)
check('taking out an account that has none changes nothing', stored == '')

before = stored
['javascript:alert(1)', 'https://x.example/"onload=1', "https://x.example/<\/script>", 'ftp://x.example'].each do |bad|
  begin
    DashboardEntry.set(3, bad)
    check("refused #{bad}", false)
  rescue RuntimeError
    check("a bad address is refused before anything is written: #{bad}", stored == before)
  end
end
check('damaged stored text starts again', DashboardEntry.stored('<script>/*inbox-core-entries*/{not json/*end-inbox-core-entries*/</script>') == {})
RUBY

docker run --rm -v "$chatwoot:/chatwoot:ro" -v "$work:/work" ruby:3.3-alpine ruby /work/merge.rb || fail "the seed's merge of accounts"

# jsdom pinned: the markup assertions depend on its DOM, not on a moving release.
(cd "$work" && npm install --silent --no-audit --no-fund --no-package-lock --prefix "$work" jsdom@31.3.0 >/dev/null 2>&1) || fail "jsdom could not be installed"
cp "$here/dashboard_entry_dom.mjs" "$work/"
(cd "$work" && node dashboard_entry_dom.mjs script.html) || fail "the script in a DOM"
echo "all passed"
