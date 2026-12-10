# A stand-in for Meta, for the end-to-end suite's Instagram tests: loaded into
# a `rails runner` process of the real Chatwoot v4.20.3, it answers every call
# Chatwoot makes to Meta's hosts with a recorded response and remembers it,
# and refuses any other connection to Meta, so nothing reaches Meta.
#
# With the stack's Sidekiq stopped, MetaStandIn.drain runs the jobs Chatwoot
# queued (its Instagram webhook job, the bot's webhook, the send to Instagram)
# in this process, where the stand-in is in place, until a condition holds.
# Everything else is Chatwoot's own code.
require 'sidekiq/api'

module MetaStandIn
  HOSTS = /(\A|\.)(instagram|facebook|fbcdn|fbsbx|cdninstagram)\.(com|net)\z/
  Blocked = Class.new(StandardError)
  Response = Struct.new(:code, :parsed_response) do
    def success? = code.between?(200, 299)
    def body = parsed_response.to_json
  end

  CALLS = []
  ERRORS = []
  # Graph API answers by Instagram-scoped id (a profile) or by message id (a story).
  PROFILES = {}
  STORIES = {}
  # Unified Login: the Instagram accounts the signed-in person shares with the
  # app, as { 'id' => ..., 'username' => ... }.
  ASSIGNED = []

  module_function

  def meta?(url)
    URI(url.to_s).host.to_s.match?(HOSTS)
  rescue URI::InvalidURIError
    false
  end

  def answer(method, url, options)
    uri = URI(url.to_s)
    query = (options[:query] || {}).to_h.transform_keys(&:to_s).except('access_token')
    body = options[:body]
    body = JSON.parse(body.to_json) if body
    code, parsed = respond(method, uri, body)
    CALLS << { 'method' => method.to_s.upcase, 'host' => uri.host, 'path' => uri.path, 'query' => query,
               'body' => body, 'response' => parsed }
    Response.new(code, parsed)
  end

  def respond(method, uri, body)
    id = uri.path.split('/').reject(&:empty?)[1]
    return [200, { 'success' => true }] if uri.path.end_with?('/subscribed_apps')

    if method == :get && uri.path.end_with?('/oauth/access_token')
      [200, { 'access_token' => "standin-system-user-token-#{SecureRandom.hex(4)}", 'token_type' => 'bearer' }]
    elsif method == :get && uri.path.end_with?('/me/assigned_instagram_accounts')
      [200, { 'data' => ASSIGNED }]
    elsif method == :post && uri.path.end_with?('/messages')
      [200, { 'recipient_id' => body.dig('recipient', 'id'), 'message_id' => message_id(uri, id) }]
    elsif method == :get && PROFILES.key?(id)
      [200, PROFILES[id]]
    elsif method == :get && STORIES.key?(id)
      [200, STORIES[id]]
    else
      [400, { 'error' => { 'message' => 'Unsupported get request (stand-in)', 'type' => 'IGApiException', 'code' => 100 } }]
    end
  end

  # Instagram Login's send API answers with an opaque id. Unified Login's
  # (graph.facebook.com) answers in the encoding Meta was seen to use, a
  # base64 of new_ig_dm_item:1:IGMessageID:<account>:<thread>:<message> with
  # Z, /, + and = written ZA, ZB, ZC and ZD; its echo of the same message comes
  # as ig_dm_item. Chatwoot v4.20.0 and later treat the two as one message.
  def message_id(uri, account)
    return "standin-mid-#{SecureRandom.hex(8)}" unless uri.host == 'graph.facebook.com'

    raw = "new_ig_dm_item:1:IGMessageID:#{account}:#{rand(10**15)}:#{rand(10**18)}"
    Base64.strict_encode64(raw).gsub(%r{[Z/+=]}) { |c| "Z#{{ 'Z' => 'A', '/' => 'B', '+' => 'C', '=' => 'D' }[c]}" }
  end

  def picture
    file = Tempfile.new(['standin', '.png'])
    # A 1 x 1 PNG.
    file.binmode
    file.write(Base64.decode64('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg=='))
    file.rewind
    file.define_singleton_method(:original_filename) { 'standin.png' }
    file.define_singleton_method(:content_type) { 'image/png' }
    file
  end

  def run(item)
    if item['wrapped']
      ActiveJob::Base.execute(item['args'].first)
    else
      item['class'].constantize.new.perform(*item['args'])
    end
  rescue StandardError => e
    ERRORS << "#{item['wrapped'] || item['class']}: #{e.class}: #{e.message}"
  end

  # Runs every job that is due, once; returns how many ran.
  def run_due_jobs
    ran = 0
    Sidekiq::Queue.all.each do |queue|
      queue.each do |job|
        next unless job.delete

        run(job.item)
        ran += 1
      end
    end
    [Sidekiq::ScheduledSet.new, Sidekiq::RetrySet.new].each do |set|
      set.each do |job|
        next if job.at > Time.current || !job.delete

        run(job.item)
        ran += 1
      end
    end
    ran
  end

  # Runs Chatwoot's jobs until the block is true with nothing left to run, or
  # `seconds` pass. Returns whether the block came true.
  def drain(seconds: 60)
    deadline = Time.current + seconds
    loop do
      ran = run_due_jobs
      return true if ran.zero? && yield
      return false if Time.current > deadline

      sleep 0.3 if ran.zero?
    end
  end

  def report(extra = {})
    puts({ calls: CALLS, errors: ERRORS }.merge(extra).to_json)
  end
end

HTTParty.singleton_class.prepend(Module.new do
  %i[get post delete].each do |method|
    define_method(method) do |url, options = {}, &block|
      MetaStandIn.meta?(url) ? MetaStandIn.answer(method, url, options) : super(url, options, &block)
    end
  end
end)

Down.singleton_class.prepend(Module.new do
  def download(url, *args, **options, &block)
    return super unless MetaStandIn.meta?(url)

    MetaStandIn::CALLS << { 'method' => 'DOWNLOAD', 'host' => URI(url).host, 'path' => URI(url).path }
    MetaStandIn.picture
  end
end)

SafeFetch.singleton_class.prepend(Module.new do
  def fetch(url, **options, &block)
    return super unless MetaStandIn.meta?(url)

    MetaStandIn::CALLS << { 'method' => 'FETCH', 'host' => URI(url).host, 'path' => URI(url).path }
    nil
  end
end)

# Anything the stand-in does not answer never leaves the machine.
Net::HTTP.prepend(Module.new do
  def connect
    raise MetaStandIn::Blocked, "a call to #{address} was refused: it is Meta" if address.to_s.match?(MetaStandIn::HOSTS)

    super
  end
end)
