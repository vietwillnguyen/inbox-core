# Idempotent setup of one client's Chatwoot, run with `rails runner` inside the
# rails container by deploy/chatwoot/stack.sh and deploy/demo/demo.sh.
# Made-up organisation and people only.
# Prints KEY=VALUE lines on stdout: the CHATWOOT_ ones, which the scripts write
# to their gitignored .local/tokens.env, and SEED_ADMIN_PASSWORD=kept when the
# administrator already had another password than CHATWOOT_ADMIN_PASSWORD.
# Nothing here is a real account.
#
# The organisation's names default to the worked example's. The public demo
# sets them, turns off the test fixtures (a volunteer agent and a second inbox
# for the draft tab's access checks) and widget attachments, and limits the
# pages that may embed the widget.
#
# The product's name and logo on the owner's dashboard, while the widget keeps
# the client's (docs/demo.md, "The dashboard's brand"); left as it is unless
# PRODUCT_LOGO_URL is set, as demo.sh always sets it:
#   PRODUCT_NAME, PRODUCT_LOGO_URL, BRAND_URL
#                           the product's name, its logo's address and the
#                           client's website, each required. The dashboard
#                           and its sign-in page then show the product's name
#                           and logo, the widget hides Chatwoot's "Powered by"
#                           line, and Chatwoot's emails keep the organisation's
#                           name and BRAND_URL. An empty PRODUCT_LOGO_URL puts
#                           Chatwoot's own back, "Powered by" line included.
#
# The assistant's name and icon, which staff see on the bot in Chatwoot and a
# visitor sees on every answer (the client's [agent] name and icon); the icon is
# left as it is unless BOT_AVATAR_PATH is set, as demo.sh does for a client
# that names one:
#   BOT_NAME                the bot's name (default: "Library assistant")
#   BOT_AVATAR_PATH         the icon's PNG file inside this container, which
#                           becomes the bot's avatar; empty removes the avatar.
#
# The client's logo, which the widget's header shows beside the client's name;
# left as it is unless CLIENT_LOGO_PATH is set, as demo.sh always sets it:
#   CLIENT_LOGO_PATH        the logo's file inside this container, which becomes
#                           the website inbox's avatar; empty removes the avatar.
#
# Telling people, with Chatwoot's own features (docs/chatwoot.md, "Telling a
# person"); each is off unless its variable is set:
#   HANDOFF_ASSIGNEE_EMAIL  an automation rule assigns every hand-off and held
#                           draft nobody has yet to this person, which makes
#                           Chatwoot notify them (in the dashboard, and by email
#                           and push where those are set up). It is the
#                           alternative to the service's INBOX_CORE_ASSIGNEE_ID;
#                           when both are set, the service's assignee wins.
#                           The seed makes this person a member of the website
#                           inbox and every Messenger, Instagram and email inbox, since Chatwoot only
#                           assigns a member of the conversation's inbox.
#                           They also get the folder "With the assistant"
#                           (below), as every person the seed makes does.
#   BUSINESS_HOURS          the inbox's working hours, such as
#                           "tue-fri 08:00-18:00, sat 09:00-16:00", or
#                           "sun-sat all-day" for always open; days not named
#                           are closed. With BUSINESS_TIMEZONE (an IANA name)
#                           and OUT_OF_OFFICE_TEXT, Chatwoot sends that text
#                           once a day to a visitor who writes out of hours.
#                           In hours, the widget shows the reply time; out of
#                           them with nobody online, when a person will be back.
#
# Reading the conversation so far (docs/chatwoot.md); off unless set:
#   HISTORY_READER          true when the client's [history] reads the
#                           conversation so far, which a bot's token may not:
#                           the seed makes one dedicated agent for this
#                           account, the history reader, a member of exactly
#                           the inboxes the bot answers, and prints its token as
#                           CHATWOOT_HISTORY_TOKEN. Anything else removes a
#                           reader made before, its token first.
#
# Facebook Messenger (docs/messenger.md); off unless FB_APP_ID is set:
#   FB_APP_ID, FB_APP_SECRET, FB_VERIFY_TOKEN, FACEBOOK_API_VERSION
#                           the Meta app's ID and secret, the webhook verify
#                           token you chose, and the Graph API version (such as
#                           v24.0). Chatwoot v4.20.3 reads these from its
#                           installation config, not the environment, once the
#                           database is prepared (lib/global_config_service.rb),
#                           so the seed writes them there on every run. It also
#                           attaches the bot to every Messenger inbox, which the
#                           owner connects in the dashboard first.
#
# Instagram direct messages (docs/instagram.md), through Meta's Unified Login
# when INSTAGRAM_CONFIGURATION_ID is set, else through Instagram Login when
# INSTAGRAM_APP_ID is set, else off:
#   INSTAGRAM_CONFIGURATION_ID
#                           the configuration ID the Meta app's "API setup with
#                           Unified login" shows. Unified Login also uses the
#                           Meta app's ID and secret, FB_APP_ID and FB_APP_SECRET
#                           unless INSTAGRAM_UNIFIED_APP_ID and
#                           INSTAGRAM_UNIFIED_APP_SECRET name another app's, and
#                           the webhook verify token INSTAGRAM_VERIFY_TOKEN, or
#                           FB_VERIFY_TOKEN when that is not set. It needs
#                           Chatwoot's Active Record encryption keys, which
#                           stack.sh and demo.sh make. Any INSTAGRAM_APP_ID is
#                           then left unused.
#   INSTAGRAM_APP_ID, INSTAGRAM_APP_SECRET, INSTAGRAM_VERIFY_TOKEN
#                           Instagram Login, for a Meta app that still offers
#                           it: the Instagram app ID and secret its Instagram
#                           use case shows (not the Meta App ID), and the
#                           webhook verify token you chose.
#                           Both are written to the installation config the
#                           same way.
#   INSTAGRAM_API_VERSION   optional; Chatwoot uses v22.0 unless it is set.
#                           The bot is attached to every Instagram inbox too.
#
# Email, through a Gmail mailbox (docs/chatwoot.md, "Email"); off unless
# GOOGLE_OAUTH_CLIENT_ID is set:
#   GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET
#                           the Google Cloud OAuth client the owner made for
#                           the mailbox. Chatwoot v4.20.3 reads them from its
#                           installation config once the database is prepared
#                           (GlobalConfigService.load, as for Messenger), so the
#                           seed writes them there on every run. It also turns
#                           ENABLE_GOOGLE_OAUTH_LOGIN off: the same client would
#                           otherwise offer "Sign in with Google" on the
#                           dashboard's sign-in page, and people here sign in
#                           with a password. The dashboard shows the Gmail
#                           option only when the Rails container has
#                           GOOGLE_OAUTH_CLIENT_ID in its environment, which
#                           compose.yaml passes. The owner adds the inbox in the
#                           dashboard, signing in to Google as the mailbox; the
#                           bot is attached to every email inbox on the next
#                           seed run.
admin_email = ENV.fetch('CHATWOOT_ADMIN_EMAIL')
admin_password = ENV.fetch('CHATWOOT_ADMIN_PASSWORD')
test_fixtures = ENV.fetch('TEST_FIXTURES', 'true') == 'true'
agent_email = ENV.fetch('CHATWOOT_AGENT_EMAIL') if test_fixtures
agent_password = ENV.fetch('CHATWOOT_AGENT_PASSWORD') if test_fixtures
bot_url = ENV.fetch('BOT_OUTGOING_URL')
tab_url = ENV.fetch('DASHBOARD_APP_URL')
widget_origin = ENV.fetch('WIDGET_ORIGIN')
fallback_text = ENV.fetch('FALLBACK_TEXT')
org_name = ENV.fetch('ORG_NAME', 'Brambleford Tool Library')
tagline = ENV.fetch('WIDGET_TAGLINE', 'Ask about opening hours, borrowing and workshops.')
bot_name = ENV.fetch('BOT_NAME', 'Library assistant')
category_labels = ENV.fetch('CATEGORY_LABELS',
                            'faq membership reservation damage_report donation press complaint other').split
attachments = ENV.fetch('WIDGET_ATTACHMENTS', 'true') == 'true'
allowed_domains = ENV.fetch('WIDGET_ALLOWED_DOMAINS', '')
handoff_assignee_email = ENV.fetch('HANDOFF_ASSIGNEE_EMAIL', '')
history_reader = ENV.fetch('HISTORY_READER', 'false') == 'true'
business_hours = ENV.fetch('BUSINESS_HOURS', '')
business_timezone = ENV.fetch('BUSINESS_TIMEZONE', 'UTC')
out_of_office_text = ENV.fetch('OUT_OF_OFFICE_TEXT', '')
# The chat bubble's colour, as #rrggbb; empty leaves whatever the inbox has.
widget_color = ENV.fetch('WIDGET_COLOR', '')
fb_app_id = ENV.fetch('FB_APP_ID', '')
instagram_app_id = ENV.fetch('INSTAGRAM_APP_ID', '')
instagram_configuration_id = ENV.fetch('INSTAGRAM_CONFIGURATION_ID', '')
google_client_id = ENV.fetch('GOOGLE_OAUTH_CLIENT_ID', '')

# Instagram's settings, checked before anything is changed. Chatwoot reads
# them from its installation config, like Messenger's (below). Its own Human
# Agent window stays off for Messenger's reason. INSTAGRAM_LOGIN_METHOD picks
# how Super Admin's "Add Inbox > Instagram" signs in; inboxes made before keep
# theirs. INSTAGRAM_API_VERSION is locked in Super Admin and defaults to v22.0;
# it is written only when given.
instagram = nil
if instagram_configuration_id.present?
  # Meta's Unified Login (Facebook Login for Business), the only way a Meta app
  # made since Instagram Login closed to new apps can connect an Instagram
  # account (app/controllers/instagram/callbacks_controller.rb).
  instagram = {
    'INSTAGRAM_LOGIN_METHOD' => 'unified_login',
    'INSTAGRAM_UNIFIED_APP_ID' => ENV.fetch('INSTAGRAM_UNIFIED_APP_ID', '').presence || fb_app_id,
    'INSTAGRAM_UNIFIED_APP_SECRET' => ENV.fetch('INSTAGRAM_UNIFIED_APP_SECRET', '').presence ||
                                      ENV.fetch('FB_APP_SECRET', ''),
    'INSTAGRAM_CONFIGURATION_ID' => instagram_configuration_id,
    'INSTAGRAM_VERIFY_TOKEN' => ENV.fetch('INSTAGRAM_VERIFY_TOKEN', '').presence || ENV.fetch('FB_VERIFY_TOKEN', ''),
    'ENABLE_INSTAGRAM_CHANNEL_HUMAN_AGENT' => false
  }
  unless instagram_configuration_id.match?(/\A\d+\z/)
    raise 'INSTAGRAM_CONFIGURATION_ID must be the Unified Login configuration ID, digits only'
  end
  unless instagram['INSTAGRAM_UNIFIED_APP_ID'].match?(/\A\d+\z/)
    raise "Instagram's Unified Login needs the Meta app ID, digits only: set FB_APP_ID (or INSTAGRAM_UNIFIED_APP_ID)"
  end
  if instagram['INSTAGRAM_UNIFIED_APP_SECRET'].empty?
    raise "Instagram's Unified Login needs the Meta app secret: set FB_APP_SECRET (or INSTAGRAM_UNIFIED_APP_SECRET)"
  end
  if instagram['INSTAGRAM_VERIFY_TOKEN'].empty?
    raise "Instagram's Unified Login needs a webhook verify token: set INSTAGRAM_VERIFY_TOKEN (or FB_VERIFY_TOKEN)"
  end
  # Chatwoot keeps the sign-in it is finishing encrypted and refuses to start
  # one without these (app/services/instagram/unified_login_service.rb).
  unless Chatwoot.encryption_configured?
    raise "Instagram's Unified Login needs Chatwoot's Active Record encryption keys " \
          '(ACTIVE_RECORD_ENCRYPTION_*), which stack.sh up and demo.sh up add to their secrets'
  end
elsif instagram_app_id.present?
  # Instagram Login (Instagram Business Login), for a Meta app that still has it.
  instagram = {
    'INSTAGRAM_LOGIN_METHOD' => 'instagram_login',
    'INSTAGRAM_APP_ID' => instagram_app_id,
    'INSTAGRAM_APP_SECRET' => ENV.fetch('INSTAGRAM_APP_SECRET', ''),
    'INSTAGRAM_VERIFY_TOKEN' => ENV.fetch('INSTAGRAM_VERIFY_TOKEN', ''),
    'ENABLE_INSTAGRAM_CHANNEL_HUMAN_AGENT' => false
  }
  raise 'INSTAGRAM_APP_ID must be the Instagram app ID, digits only' unless instagram_app_id.match?(/\A\d+\z/)
  if instagram.values_at('INSTAGRAM_APP_SECRET', 'INSTAGRAM_VERIFY_TOKEN').any?(&:empty?)
    raise 'INSTAGRAM_APP_SECRET and INSTAGRAM_VERIFY_TOKEN must be set'
  end
end
if instagram
  instagram_version = ENV.fetch('INSTAGRAM_API_VERSION', '')
  unless instagram_version.empty?
    raise 'INSTAGRAM_API_VERSION must look like v24.0' unless instagram_version.match?(/\Av\d+\.\d+\z/)

    instagram['INSTAGRAM_API_VERSION'] = instagram_version
  end
end

# Gmail's settings, checked before anything is changed. A Google client ID ends
# in .apps.googleusercontent.com; a value without it is most likely the secret
# or the project's ID in the wrong place.
google = nil
unless google_client_id.empty?
  google = {
    'GOOGLE_OAUTH_CLIENT_ID' => google_client_id,
    'GOOGLE_OAUTH_CLIENT_SECRET' => ENV.fetch('GOOGLE_OAUTH_CLIENT_SECRET', ''),
    'ENABLE_GOOGLE_OAUTH_LOGIN' => false
  }
  unless google_client_id.match?(/\A[\w.-]+\.apps\.googleusercontent\.com\z/)
    raise 'GOOGLE_OAUTH_CLIENT_ID must be the OAuth client ID, ending in .apps.googleusercontent.com'
  end
  raise 'GOOGLE_OAUTH_CLIENT_SECRET must be set with GOOGLE_OAUTH_CLIENT_ID' if google['GOOGLE_OAUTH_CLIENT_SECRET'].empty?
end

Redis::Alfred.delete(Redis::Alfred::CHATWOOT_INSTALLATION_ONBOARDING)

account = Account.find_or_create_by!(name: org_name)
# No visitor IP addresses on contacts (configs_controller.rb, contact.rb). Off by default; kept off on purpose.
account.disable_features!('ip_lookup')

def person(email, password, name, type = nil)
  user = User.find_by(email: email)
  return user if user

  user = User.new(name: name, email: email, password: password)
  user.type = type if type
  user.skip_confirmation!
  user.save!
  user
end

# Writes installation settings where GlobalConfigService.load reads them, as
# Super Admin > Settings would. Whether Super Admin may edit one (locked) is
# left as Chatwoot made it.
def install_settings(values)
  values.each do |name, value|
    config = InstallationConfig.find_or_initialize_by(name: name)
    config.value = value
    config.locked = false if config.new_record?
    config.save!
  end
  GlobalConfig.clear_cache
end

# The owner is named after the organisation. An owner the seed made before
# that still has its old placeholder name and is renamed; a name the owner
# chose in Profile settings is theirs and is kept.
admin_name = "#{org_name} Admin"
admin = person(admin_email, admin_password, admin_name, 'SuperAdmin')
admin.update!(name: admin_name) if admin.name == 'Example Admin'
# Made once: a password changed since (in Profile settings) or given anew is
# not set here, so the scripts can say the one given does not sign in.
admin_password_kept = !admin.valid_password?(admin_password)
AccountUser.find_or_create_by!(account: account, user: admin) { |au| au.role = :administrator }
people = [admin]
if test_fixtures
  agent = person(agent_email, agent_password, 'Example Volunteer')
  AccountUser.find_or_create_by!(account: account, user: agent) { |au| au.role = :agent }
  people << agent
end

# The visitor sees the inbox's name in the widget header, so it is the organisation's.
# Only a website widget inbox is this one: a Messenger, Instagram or email inbox
# is often named after the organisation too, and its channel has no widget
# settings. The oldest is taken when there are several.
inbox = account.inboxes.where(channel_type: 'Channel::WebWidget', name: ['Website chat', org_name])
               .order(:id).first
unless inbox
  widget = Channel::WebWidget.create!(account: account, website_url: widget_origin,
                                      welcome_title: org_name, welcome_tagline: tagline)
  inbox = Inbox.create!(account: account, name: org_name, channel: widget)
end
inbox.update!(name: org_name)
# The widget asks for nothing and stores nothing beyond the conversation: no
# transcript emails, no satisfaction survey, and (in the demo) no file uploads.
inbox.channel.update!(welcome_title: org_name, welcome_tagline: tagline, continuity_via_email: false,
                      attachments: attachments, allowed_domains: allowed_domains)
inbox.channel.update!(widget_color: widget_color) unless widget_color.empty?
inbox.update!(csat_survey_enabled: false)
people.each { |user| InboxMember.find_or_create_by!(user: user, inbox: inbox) }
# The email-collect prompt posts two template messages with a new conversation,
# and the bot receives those too. When this service is down, each failed
# delivery opens the conversation at the same moment and the fallback rule
# below fires once per opening, so the visitor gets the holding message three
# times. Without the prompt there is one delivery per visitor message.
inbox.update!(enable_email_collect: false)

# A second inbox the volunteer is not a member of, for the draft tab's access checks.
if test_fixtures
  other = account.inboxes.where(channel_type: 'Channel::Api', name: 'Staff only').order(:id).first
  unless other
    channel = Channel::Api.create!(account: account)
    other = Inbox.create!(account: account, name: 'Staff only', channel: channel)
  end
  InboxMember.find_or_create_by!(user: admin, inbox: other)
end

# The visitor sees the bot's name on every answer.
bot = AgentBot.find_by(account: account, name: ['inbox-core', bot_name]) ||
      AgentBot.create!(account: account, name: bot_name)
bot.update!(name: bot_name, outgoing_url: bot_url,
            description: 'inbox-core: guard, triage, handle, deliver, hand off')
# The bot's icon, the avatar Chatwoot shows beside its name. Attached only when
# the file differs from the stored one, so a seed run again uploads nothing. A
# missing file stops the seed here, before the inbox is attached.
if ENV.key?('BOT_AVATAR_PATH')
  bot_avatar = ENV.fetch('BOT_AVATAR_PATH')
  if bot_avatar.empty?
    bot.avatar.purge if bot.avatar.attached?
  else
    raise "BOT_AVATAR_PATH #{bot_avatar} is not a file" unless File.file?(bot_avatar)

    if !bot.avatar.attached? || bot.avatar.blob.checksum != Digest::MD5.file(bot_avatar).base64digest
      File.open(bot_avatar, 'rb') do |file|
        bot.update!(avatar: { io: file, filename: File.basename(bot_avatar), content_type: 'image/png' })
      end
    end
  end
end
abi = AgentBotInbox.find_or_initialize_by(inbox: inbox)
abi.update!(account: account, agent_bot: bot, status: :active)

# Facebook Messenger. GlobalConfigService.load returns a prepared database's
# empty row before it ever looks at the environment, so the settings go into
# InstallationConfig, as Super Admin > Settings > Facebook would write them.
# The Human Agent window stays off: it needs Meta's approval, and inbox-core
# sends approved drafts with the bot's token, which Chatwoot never tags for it,
# so the draft tab's 24-hour check relies on Chatwoot's window being 24 hours.
unless fb_app_id.empty?
  messenger = {
    'FB_APP_ID' => fb_app_id,
    'FB_APP_SECRET' => ENV.fetch('FB_APP_SECRET', ''),
    'FB_VERIFY_TOKEN' => ENV.fetch('FB_VERIFY_TOKEN', ''),
    'FACEBOOK_API_VERSION' => ENV.fetch('FACEBOOK_API_VERSION', ''),
    'ENABLE_MESSENGER_CHANNEL_HUMAN_AGENT' => false
  }
  raise 'FB_APP_ID must be the Meta app ID, digits only' unless fb_app_id.match?(/\A\d+\z/)
  raise 'FB_APP_SECRET and FB_VERIFY_TOKEN must be set' if messenger.values_at('FB_APP_SECRET', 'FB_VERIFY_TOKEN').any?(&:empty?)
  raise 'FACEBOOK_API_VERSION must look like v24.0' unless messenger['FACEBOOK_API_VERSION'].match?(/\Av\d+\.\d+\z/)

  install_settings(messenger)
end

# Instagram direct messages, through Chatwoot's Instagram inbox; checked at
# the top.
install_settings(instagram) if instagram

# Email through Gmail, through Chatwoot's Google sign-in; checked at the top.
install_settings(google) if google

# The product's name and logo on the owner's dashboard and its sign-in page, as
# Super Admin > Settings writes branding on editions that offer it. The
# community edition has no page for it, and nothing in it puts Chatwoot's back
# (the enterprise edition resets these for its free plan): the dashboard reads
# them from the installation config like any other setting.
# The widget reads the same LOGO_THUMBNAIL and INSTALLATION_NAME for its
# "Powered by" line (Chatwoot v4.20.3's app/javascript/shared/components/
# Branding.vue), so they cannot name the client there and the product on the
# dashboard: the account's disable_branding feature hides that line instead, and
# the widget's header shows the client's name and, below, its logo.
if ENV.key?('PRODUCT_LOGO_URL')
  product_logo = ENV.fetch('PRODUCT_LOGO_URL')
  hide_powered_by = !product_logo.empty?
  branding = if product_logo.empty?
               # Chatwoot's own, as config/installation_config.yml ships them.
               names = %w[INSTALLATION_NAME BRAND_NAME LOGO LOGO_DARK LOGO_THUMBNAIL BRAND_URL
                          WIDGET_BRAND_URL DISPLAY_MANIFEST]
               ConfigLoader.new.general_configs.select { |c| names.include?(c['name']) }
                           .to_h { |c| [c['name'], c['value']] }
             else
               product_name = ENV.fetch('PRODUCT_NAME', '').strip
               brand_url = ENV.fetch('BRAND_URL', '')
               raise 'PRODUCT_NAME must be set' if product_name.empty?
               raise 'PRODUCT_LOGO_URL must be an http(s) address' unless product_logo.match?(%r{\Ahttps?://\S+\z})
               raise 'BRAND_URL must be an http(s) address' unless brand_url.match?(%r{\Ahttps?://\S+\z})

               {
                 # The tab's title and the sign-in page's heading.
                 'INSTALLATION_NAME' => product_name,
                 # The name in Chatwoot's emails, which contacts get too.
                 'BRAND_NAME' => org_name,
                 # The sign-in page, light and dark: one logo for both.
                 'LOGO' => product_logo,
                 'LOGO_DARK' => product_logo,
                 # The sidebar and the tab's icon.
                 'LOGO_THUMBNAIL' => product_logo,
                 # Where the emails' "Powered by" leads, and the widget's
                 # should the line show again.
                 'BRAND_URL' => brand_url,
                 'WIDGET_BRAND_URL' => brand_url,
                 # Off: Chatwoot's own icons, which the tab would show instead
                 # of the logo, and its upgrade notices.
                 'DISPLAY_MANIFEST' => false
               }
             end
  install_settings(branding)
  # The widget's "Powered by" line, hidden while the dashboard carries the
  # product's brand. A premium feature on Chatwoot's cloud; the community
  # edition honours it like any other account feature.
  if account.feature_enabled?('disable_branding') != hide_powered_by
    hide_powered_by ? account.enable_features('disable_branding') : account.disable_features('disable_branding')
    account.save!
  end
end

# The client's logo beside its name in the widget's header: the website inbox's
# avatar, as Settings > Inboxes sets it. Attached only when the file differs
# from the one stored, so a seed run again uploads nothing.
if ENV.key?('CLIENT_LOGO_PATH')
  client_logo = ENV.fetch('CLIENT_LOGO_PATH')
  if client_logo.empty?
    inbox.avatar.purge if inbox.avatar.attached?
  elsif !inbox.avatar.attached? || inbox.avatar.blob.checksum != Digest::MD5.file(client_logo).base64digest
    File.open(client_logo, 'rb') do |file|
      inbox.update!(avatar: { io: file, filename: File.basename(client_logo) })
    end
  end
end

# Every Messenger, Instagram and email inbox the owner has connected is
# answered by the bot too. Chatwoot creates one through Facebook Login, Unified
# Login or Instagram Login, or Google sign-in, in the dashboard, so this takes
# effect on the first seed run after that.
page_inboxes = account.inboxes.where(channel_type: 'Channel::FacebookPage').to_a
instagram_inboxes = account.inboxes.where(channel_type: 'Channel::Instagram').to_a
email_inboxes = account.inboxes.where(channel_type: 'Channel::Email').to_a
(page_inboxes + instagram_inboxes + email_inboxes).each do |channel_inbox|
  AgentBotInbox.find_or_initialize_by(inbox: channel_inbox).update!(account: account, agent_bot: bot, status: :active)
end
# The bot resolves machine mail (an out-of-office reply, a notification from a
# no-reply address, a newsletter) in an email inbox, and Chatwoot sends a
# satisfaction survey on every resolution in an inbox that has one on
# (CsatSurveyListener, CsatSurveyService#should_send_csat_survey?), by email to
# whatever sent that mail. An inbox starts with the survey off; this keeps it
# off, so a resolution in an email inbox never sends one.
email_inboxes.each do |email_inbox|
  email_inbox.update!(csat_survey_enabled: false) if email_inbox.csat_survey_enabled?
end

# The history reader, after the bot's inboxes are known. It is never a person:
# its address is under .invalid (RFC 2606), so no email, password reset
# included, ever reaches it, and its password is never kept. It is always
# offline with auto_offline on, so inbox auto-assignment never picks it:
# OnlineStatusTracker counts a member with auto_offline off as present, and
# assigns only to one whose status is online. It asks for no notification
# (an account member starts with the assignment ones). Its membership is set
# again on every run, so an inbox connected later is read too, and one the bot
# no longer answers is not.
reader_email = "history-reader-#{account.id}@inbox-core.invalid"
reader = User.find_by(email: reader_email)
if history_reader
  reader ||= person(reader_email, "#{SecureRandom.alphanumeric(40)}aA1!", 'History reader (inbox-core, not a person)')
  reader_member = AccountUser.find_or_create_by!(account: account, user: reader) { |au| au.role = :agent }
  reader_member.update!(role: :agent, availability: :offline, auto_offline: true)
  reader_setting = NotificationSetting.find_or_create_by!(account: account, user: reader)
  reader_setting.selected_email_flags = []
  reader_setting.selected_push_flags = []
  reader_setting.save!
  bot_inbox_ids = AgentBotInbox.where(agent_bot: bot, status: :active).pluck(:inbox_id)
  reader.inbox_members.where.not(inbox_id: bot_inbox_ids).destroy_all
  bot_inbox_ids.each { |inbox_id| InboxMember.find_or_create_by!(user: reader, inbox_id: inbox_id) }
  reader_token = reader.access_token || AccessToken.create!(owner: reader)
elsif reader
  # The token first, so it stops reading at once; Chatwoot removes the rest in
  # the background, as for an agent deleted in the dashboard.
  reader.access_token&.destroy!
  AccountUser.where(user: reader).destroy_all
  reader.inbox_members.destroy_all
  reader.destroy!
end

(%w[inbox-core handoff draft-pending classifier-unavailable inbox-core-unavailable inbox-core-assigns automated] +
  category_labels).each do |title|
  account.labels.find_or_create_by!(title: title)
end

app = DashboardApp.find_or_initialize_by(account: account, title: 'inbox-core drafts')
app.user ||= admin
app.content = [{ type: 'frame', url: tab_url }]
app.save!

# When this service is down, Chatwoot opens the conversation itself
# (lib/webhooks/trigger.rb) and tells the visitor nothing. This rule sends the
# visitor a holding message when a conversation is opened with no labels.
# inbox-core labels every conversation it processes ("inbox-core"), and labels
# a hand-off before it opens one, so an agent taking over a conversation the
# bot handled does not trigger it. What is left is a conversation the service
# never saw, opened by Chatwoot's bot-failure path (or by a person from the
# status menu). Conditions on the assignee do not work: inbox auto-assignment
# gives the conversation to an online agent as Chatwoot opens it.
# The rule is limited to the account's website widget inboxes. In an email,
# Messenger or Instagram inbox an unlabelled conversation is opened for other
# reasons too: mail Chatwoot imported before the bot was attached, a resolved
# conversation reopened by new mail, or a person changing its status. There
# the rule would send the holding message to a real person, by email for an
# email inbox. A website inbox added later in the dashboard gets the rule on
# the next seed run.
website_inbox_ids = account.inboxes.where(channel_type: 'Channel::WebWidget').order(:id).pluck(:id)
rule = AutomationRule.find_or_initialize_by(account: account, name: 'inbox-core unavailable')
rule.update!(
  description: 'Holding message on the website chat when the inbox-core service could not be reached',
  event_name: 'conversation_opened',
  active: true,
  conditions: [
    { attribute_key: 'labels', filter_operator: 'is_not_present', values: [], query_operator: 'AND' },
    { attribute_key: 'inbox_id', filter_operator: 'equal_to', values: website_inbox_ids, query_operator: nil }
  ],
  actions: [
    { action_name: 'send_message', action_params: [fallback_text] },
    { action_name: 'add_label', action_params: ['inbox-core-unavailable'] }
  ]
)

# Hand-off alerts, the alternative to the service's own INBOX_CORE_ASSIGNEE_ID.
# The bot labels a hand-off ("handoff") or a held draft ("draft-pending") and
# then opens it, which is Chatwoot's conversation_opened event; this rule then
# assigns it, so Chatwoot notifies the assignee (it does not notify an
# assignment made while a conversation is still pending). It skips a
# conversation nobody needs assigning: one an agent already has (inbox
# auto-assignment gives it to an agent online as it opens), and one labelled
# inbox-core-assigns, which the service adds when it assigns the conversation
# itself right after opening it. So when both are configured the service's
# assignee wins and nobody is notified twice.
handoff_rule = AutomationRule.find_or_initialize_by(account: account, name: 'inbox-core hand-off')
on_call = User.find_by!(email: handoff_assignee_email) unless handoff_assignee_email.empty?
if on_call.nil?
  handoff_rule.destroy if handoff_rule.persisted?
else
  ([inbox] + page_inboxes + instagram_inboxes + email_inboxes).each do |member_of|
    InboxMember.find_or_create_by!(user: on_call, inbox: member_of)
  end
  handoff_rule.update!(
    description: 'Assign a hand-off or a held draft nobody has to the person on call, so Chatwoot notifies them',
    event_name: 'conversation_opened',
    active: true,
    conditions: [
      { attribute_key: 'labels', filter_operator: 'equal_to', values: %w[handoff draft-pending], query_operator: 'AND' },
      { attribute_key: 'labels', filter_operator: 'not_equal_to', values: %w[inbox-core-assigns], query_operator: 'AND' },
      { attribute_key: 'assignee_id', filter_operator: 'is_not_present', values: [], query_operator: nil }
    ],
    actions: [{ action_name: 'assign_agent', action_params: [on_call.id] }]
  )
  # New account members get these by default (app/models/account_user.rb); set
  # them again so a seed run always leaves the person on call notified.
  setting = NotificationSetting.find_or_create_by!(account: account, user: on_call)
  setting.selected_email_flags = (setting.selected_email_flags | [:email_conversation_assignment])
  setting.selected_push_flags = (setting.selected_push_flags | [:push_conversation_assignment])
  setting.save!
end

# Where a person finds what the assistant answered. Chatwoot keeps a
# conversation the bot answered pending (the bot's queue) and assigned to
# nobody, and the dashboard opens its conversation list on "Mine" with the
# status kept in the person's settings, "Open" until they pick another
# (ChatList.vue), so no tab shows one. A folder in the sidebar, Chatwoot's
# saved filter for status pending, written as the dashboard writes one
# (filterQueryGenerator.js), lists them for every person here and the person on
# call. The folder is the seed's: each run sets its filter again, and makes it
# again if it was deleted or renamed (docs/chatwoot.md, "Telling a person").
assistant_folder = { 'payload' => [{ 'attribute_key' => 'status', 'filter_operator' => 'equal_to',
                                     'values' => ['pending'], 'query_operator' => nil }] }
(people + [on_call]).compact.uniq.each do |user|
  CustomFilter.find_or_initialize_by(account: account, user: user, filter_type: :conversation,
                                     name: 'With the assistant').update!(query: assistant_folder)
end

# Business hours and the out-of-office reply: Chatwoot's per-inbox working
# hours (app/models/concerns/out_of_offisable.rb). Outside them, a visitor's
# first message of the day gets out_of_office_text as a template message
# (app/services/message_templates/hook_execution_service.rb), which the bot
# ignores; the bot still answers what it can.
if business_hours.empty?
  inbox.update!(working_hours_enabled: false)
else
  days = %w[sun mon tue wed thu fri sat]
  open_days = {}
  business_hours.split(',').map(&:strip).each do |part|
    span, hours = part.split(/\s+/, 2)
    from, to = span.split('-')
    first = days.index(from)
    last = days.index(to || from)
    raise "BUSINESS_HOURS: unknown day in #{part.inspect}" if first.nil? || last.nil?

    if hours == 'all-day'
      (first..last).each { |day| open_days[day] = :all_day }
      next
    end

    match = hours.to_s.match(/\A(\d{2}):(\d{2})-(\d{2}):(\d{2})\z/)
    raise "BUSINESS_HOURS: hours must be HH:MM-HH:MM or all-day in #{part.inspect}" unless match

    (first..last).each { |day| open_days[day] = match.captures.map(&:to_i) }
  end
  inbox.update!(working_hours_enabled: true, timezone: business_timezone, out_of_office_message: out_of_office_text)
  (0..6).each do |day|
    hours = inbox.working_hours.find_or_initialize_by(day_of_week: day)
    if open_days[day] == :all_day
      # Chatwoot sets the hours of an all-day row itself (00:00-23:59).
      hours.update!(closed_all_day: false, open_all_day: true)
    elsif open_days[day]
      hours.update!(closed_all_day: false, open_all_day: false, open_hour: open_days[day][0], open_minutes: open_days[day][1],
                    close_hour: open_days[day][2], close_minutes: open_days[day][3])
    else
      hours.update!(closed_all_day: true, open_all_day: false, open_hour: nil, open_minutes: nil,
                    close_hour: nil, close_minutes: nil)
    end
  end
end

puts "CHATWOOT_ACCOUNT_ID=#{account.id}"
puts "CHATWOOT_INBOX_ID=#{inbox.id}"
puts "CHATWOOT_OTHER_INBOX_ID=#{other.id}" if test_fixtures
puts "CHATWOOT_WEBSITE_TOKEN=#{inbox.channel.website_token}"
puts "CHATWOOT_MESSENGER_INBOX_IDS=#{page_inboxes.map(&:id).join(',')}"
puts "CHATWOOT_INSTAGRAM_INBOX_IDS=#{instagram_inboxes.map(&:id).join(',')}"
puts "CHATWOOT_EMAIL_INBOX_IDS=#{email_inboxes.map(&:id).join(',')}"
puts "CHATWOOT_BOT_TOKEN=#{bot.access_token.token}"
puts "CHATWOOT_BOT_SECRET=#{bot.secret}"
puts "CHATWOOT_ADMIN_TOKEN=#{admin.access_token.token}"
puts "CHATWOOT_ADMIN_USER_ID=#{admin.id}"
puts "CHATWOOT_HISTORY_TOKEN=#{reader_token.token}" if history_reader
puts 'SEED_ADMIN_PASSWORD=kept' if admin_password_kept
if test_fixtures
  puts "CHATWOOT_AGENT_TOKEN=#{agent.access_token.token}"
  puts "CHATWOOT_AGENT_USER_ID=#{agent.id}"
end
