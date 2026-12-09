# The owner's dashboard sign-in, checked against this project's Chatwoot, run
# with `rails runner` inside the rails container by deploy/demo/demo.sh signin.
# Reads CHATWOOT_ADMIN_EMAIL and CHATWOOT_ADMIN_PASSWORD (deploy/demo/.local/people.env),
# and CHATWOOT_ADMIN_USER_ID, the administrator the seed made (.local/tokens.env),
# and never prints the password. Prints KEY=VALUE lines on stdout:
#
#   ADMIN=matches   the administrator exists and the password is the one given
#   ADMIN=differs   the administrator exists with another password (changed in
#                   Profile settings, or people.env was made after the database)
#   ADMIN=synced    as differs, and SYNC=true set it to the one given
#   ADMIN=renamed   no user has that email, and the seeded administrator has
#                   another one (people.env's email changed since the seed);
#                   SEEDED_EMAIL=... is the one it signs in with now
#   ADMIN=moved     as renamed, and SYNC=true gave the seeded administrator the
#                   file's email and password
#   ADMIN=missing   no user has that email and there is no seeded administrator;
#                   the seed makes one
#   LOCKED=true|false  whether Chatwoot's sign-in throttle refuses sign-ins now
#   ATTEMPTS=N      the most sign-ins it has counted in a window still open
#
# Chatwoot's Rack::Attack allows 5 sign-ins in 5 minutes per address and 10 in
# 15 minutes per email (config/initializers/rack_attack.rb), counting every
# attempt, right or wrong. Behind the demo's proxy every browser on this machine
# has one address, so a few wrong passwords (a browser filling one saved from an
# earlier bring-up) refuse the right one too, until the window ends. The counts
# are deleted here, which lifts that refusal at once; nothing else is touched.
email = ENV.fetch('CHATWOOT_ADMIN_EMAIL').strip.downcase
password = ENV.fetch('CHATWOOT_ADMIN_PASSWORD')
seeded_id = ENV.fetch('CHATWOOT_ADMIN_USER_ID', '')
sync = ENV.fetch('SYNC', 'false') == 'true'

admin = User.find_by(email: email)
seeded = admin.nil? && seeded_id.match?(/\A\d+\z/) ? User.find_by(id: seeded_id) : nil
state =
  if admin.nil? && seeded.nil?
    'missing'
  elsif admin.nil? && sync
    # A local demo's address is not confirmed again: the new one signs in at once.
    # Its conversations, settings and access token stay; open dashboard sessions end.
    seeded.skip_reconfirmation!
    seeded.update!(email: email, password: password, password_confirmation: password)
    'moved'
  elsif admin.nil?
    puts "SEEDED_EMAIL=#{seeded.email}"
    'renamed'
  elsif admin.valid_password?(password)
    'matches'
  elsif sync
    # Ends the administrator's open dashboard sessions (remove_tokens_after_password_reset);
    # its access token, which the reset service uses, stays.
    admin.update!(password: password, password_confirmation: password)
    'synced'
  else
    'differs'
  end
puts "ADMIN=#{state}"

limits = { 'login/ip' => 5, 'login/email' => 10 }.to_h do |name, fallback|
  limit = Rack::Attack.throttles[name]&.limit
  [name, limit.is_a?(Integer) ? limit : fallback]
end
pattern = "#{Rack::Attack.cache.prefix}:*:login/*"
counts = $velma.with do |redis|
  redis.scan_each(match: pattern).filter_map do |key|
    name = key[%r{:\d+:(login/(?:ip|email)):}, 1]
    [key, name, redis.get(key).to_i] if name
  end
end
locked = counts.any? { |_, name, count| count > limits[name] }
puts "LOCKED=#{locked}"
puts "ATTEMPTS=#{counts.map(&:last).max || 0}"
$velma.with { |redis| counts.each { |key, _, _| redis.del(key) } }
