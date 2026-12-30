# The account seed: one client's Chatwoot account, idempotent, run with
# `rails runner -` in the rails container with seed_common.rb in front, after
# seed_installation.rb has run. Made-up organisation and people only.
#
# The hosted stack (deploy/hosted) runs it once per client against the shared
# Chatwoot. The demo (stack.sh, demo.sh) runs it right after the installation
# seed, in one script. It changes one installation setting, only to add this
# account's console address to DASHBOARD_SCRIPTS (DashboardEntry in seed_common.rb), and
# never another account or the super admin.
#
# Prints KEY=VALUE lines on stdout: the CHATWOOT_ ones, which the scripts write
# to their gitignored tokens file, and SEED_ADMIN_PASSWORD=kept when the
# account's administrator already had another password than the one given.
#
# The account's administrator, ACCOUNT_ADMIN_EMAIL and ACCOUNT_ADMIN_PASSWORD
# (CHATWOOT_ADMIN_EMAIL and CHATWOOT_ADMIN_PASSWORD when those are not set), is
# a person of this account alone, and CHATWOOT_ADMIN_TOKEN, the token this
# client's jobs use, is theirs. With ACCOUNT_ADMIN_EMAIL given the seed refuses
# a super admin there, so one client's jobs never hold a token that reaches
# the other accounts. Without it (the demo) the one administrator is both.
#
# The organisation's names default to the worked example's. The public demo
# and every hosted client set them, turn off the test fixtures (a volunteer
# agent and a second inbox for the draft tab's access checks; TEST_FIXTURES=false)
# and widget attachments, and limit the pages that may embed the widget. With
# the fixtures off, the bot is attached to every inbox the account has.
#   ACCOUNT_NAME            the account's name, which the widget shows (ORG_NAME
#                           when not set).
#   HIDE_POWERED_BY         true or false: the widget's "Powered by" line, which
#                           hides while the dashboard carries the product's
#                           brand (derived from PRODUCT_LOGO_URL when that is set
#                           and this is not).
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
#                           inbox and every Messenger, Instagram, WhatsApp and email inbox, since Chatwoot only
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
# BOT_STEP_BROKER=true says the host runs the step broker (deploy/chatwoot/step_broker.py),
# through which the console renames the bot, changes its icon and turns it on or off for an
# inbox. The seed then makes those once and leaves them alone afterwards: the bot's name and
# icon when it makes the bot, and the bot's attachment to an inbox the first time it sees the
# inbox, so a run again never puts back what an administrator changed in the console.
#
# BOT_ON_EVERY_INBOX=true attaches the bot to every inbox of the account, not
# only the website, Messenger, Instagram, WhatsApp and email ones; off unless set.
#
# Reading the conversation so far (docs/chatwoot.md); off unless set:
#   HISTORY_READER          true when the client's [history] reads the
#                           conversation so far, or its [suggestions] writes
#                           suggested answers, which a bot's token may not do:
#                           the seed makes one dedicated agent for this
#                           account, the history reader, a member of exactly
#                           the inboxes the bot answers, and prints its token as
#                           CHATWOOT_HISTORY_TOKEN. Anything else removes a
#                           reader made before, its token first.
#
explicit_admin = ENV['ACCOUNT_ADMIN_EMAIL'].present?
admin_email = ENV['ACCOUNT_ADMIN_EMAIL'].presence || ENV.fetch('CHATWOOT_ADMIN_EMAIL')
admin_password = ENV['ACCOUNT_ADMIN_PASSWORD'].presence || ENV.fetch('CHATWOOT_ADMIN_PASSWORD')
test_fixtures = ENV.fetch('TEST_FIXTURES', 'true') == 'true'
agent_email = ENV.fetch('CHATWOOT_AGENT_EMAIL') if test_fixtures
agent_password = ENV.fetch('CHATWOOT_AGENT_PASSWORD') if test_fixtures
bot_url = ENV.fetch('BOT_OUTGOING_URL')
tab_url = ENV.fetch('DASHBOARD_APP_URL')
# The same page, opened from the Settings entry (seed_common.rb, DashboardEntry) on its administrator views.
console_url = "#{tab_url}#{tab_url.include?('?') ? '&' : '?'}console=1"
raise "DASHBOARD_APP_URL must be an http(s) address, got #{tab_url}" unless console_url.match?(DashboardEntry::ADDRESS)
widget_origin = ENV.fetch('WIDGET_ORIGIN')
fallback_text = ENV.fetch('FALLBACK_TEXT')
org_name = ENV['ACCOUNT_NAME'].presence || ENV.fetch('ORG_NAME', 'Brambleford Tool Library')
tagline = ENV.fetch('WIDGET_TAGLINE', 'Ask about opening hours, borrowing and workshops.')
bot_name = ENV.fetch('BOT_NAME', 'Library assistant')
bot_avatar = ENV.fetch('BOT_AVATAR_PATH', nil)
broker = ENV.fetch('BOT_STEP_BROKER', 'false') == 'true'
# A missing icon file stops the seed before it changes anything.
raise "BOT_AVATAR_PATH #{bot_avatar} is not a file" if bot_avatar.present? && !File.file?(bot_avatar)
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

# A host that holds the account's id passes it, so a changed name renames the account
# instead of making a second, empty one. The name finds it the first time and in the demo.
account_id = ENV.fetch('CHATWOOT_ACCOUNT_ID', '')
account = if account_id.empty?
            Account.find_or_create_by!(name: org_name)
          else
            Account.find(account_id)
          end
previous_name = account.name
account.update!(name: org_name) if previous_name != org_name
# No visitor IP addresses on contacts (configs_controller.rb, contact.rb). Off by default; kept off on purpose.
account.disable_features!('ip_lookup')

# The widget's "Powered by" line, hidden while the dashboard carries the
# product's brand. A premium feature on Chatwoot's cloud; the community
# edition honours it like any other account feature.
if ENV.key?('HIDE_POWERED_BY') || ENV.key?('PRODUCT_LOGO_URL')
  hide_powered_by = if ENV.key?('HIDE_POWERED_BY')
                      ENV.fetch('HIDE_POWERED_BY') == 'true'
                    else
                      !ENV.fetch('PRODUCT_LOGO_URL').empty?
                    end
  if account.feature_enabled?('disable_branding') != hide_powered_by
    hide_powered_by ? account.enable_features('disable_branding') : account.disable_features('disable_branding')
    account.save!
  end
end

# The account's administrator is named after the organisation. One the seed made
# before that still has its old placeholder name and is renamed; a name the
# person chose in Profile settings is theirs and is kept.
admin_name = "#{org_name} Admin"
admin = person(admin_email, admin_password, admin_name)
if explicit_admin && admin.type == 'SuperAdmin'
  raise "ACCOUNT_ADMIN_EMAIL #{admin_email} is a super admin: an account's administrator must not be one"
end

if explicit_admin && AccountUser.where(user: admin).where.not(account: account).exists?
  raise "ACCOUNT_ADMIN_EMAIL #{admin_email} belongs to another account: one person administers one client's account"
end

admin.update!(name: admin_name) if admin.name == 'Example Admin'
# Made once: a password changed since (in Profile settings) or given anew is
# not set here, so the scripts can say the one given does not sign in.
admin_password_kept = !admin.valid_password?(admin_password)
# The named administrator is the account's administrator, also when they were already a member
# (an agent, say). The role they had is printed so a refused change can put it back.
admin_membership = AccountUser.find_or_initialize_by(account: account, user: admin)
admin_role_before = admin_membership.new_record? ? 'none' : admin_membership.role
admin_membership.role = :administrator
admin_membership.save!
# Printed at once, not with the rest at the end: a seed that fails after this still lets the host put the role back.
puts "SEED_ADMIN_ROLE_BEFORE=#{admin_role_before}"
$stdout.flush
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
inbox = account.inboxes.where(channel_type: 'Channel::WebWidget', name: ['Website chat', org_name, previous_name])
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

# The visitor sees the bot's name on every answer. The account's bot is the one that
# delivers to this client's address, which a rename never changes; found by name alone a
# second rename (a name that is neither the old default nor the new one) made a second bot
# and left the first one's token valid. The name is only the way to find a bot an older
# seed made, before its address was kept the same.
bot = AgentBot.where(account: account, outgoing_url: bot_url).order(:id).first ||
      AgentBot.find_by(account: account, name: ['inbox-core', bot_name])
new_bot = bot.nil?
bot ||= AgentBot.create!(account: account, name: bot_name)
# With the step broker the console owns the name and the icon once the bot exists.
bot.update!(name: bot_name) unless broker && !new_bot
bot.update!(outgoing_url: bot_url, description: 'inbox-core: guard, triage, handle, deliver, hand off')
# An account the name-based lookup already gave a second bot keeps it (deleting a bot clears
# the sender of its messages), but only the chosen bot's access token may work.
AgentBot.where(account: account, outgoing_url: bot_url).where.not(id: bot.id).find_each do |extra|
  extra.access_token&.regenerate_token
end
# The bot's icon, the avatar Chatwoot shows beside its name. Attached only when
# the file differs from the stored one, so a seed run again uploads nothing.
if bot_avatar && !(broker && !new_bot)
  if bot_avatar.empty?
    bot.avatar.purge if bot.avatar.attached?
  else
    if !bot.avatar.attached? || bot.avatar.blob.checksum != Digest::MD5.file(bot_avatar).base64digest
      File.open(bot_avatar, 'rb') do |file|
        bot.update!(avatar: { io: file, filename: File.basename(bot_avatar), content_type: 'image/png' })
      end
    end
  end
end
# The inboxes the seed has attached the bot to are kept on the account, so that with the step
# broker an inbox an administrator turned off in the console stays off.
attached_before = broker ? Array((account.custom_attributes || {})['inbox_core_bot_inboxes']) : []
attached_now = []
attach_bot = lambda do |target|
  next if broker && attached_before.include?(target.id)

  AgentBotInbox.find_or_initialize_by(inbox: target).update!(account: account, agent_bot: bot, status: :active)
  attached_now << target.id
end
attach_bot.call(inbox)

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

# Every Messenger, Instagram, WhatsApp and email inbox the owner has connected is
# answered by the bot too. Chatwoot creates one through Facebook Login, Unified
# Login or Instagram Login, the WhatsApp Cloud manual setup, or Google sign-in, in the dashboard, so this takes
# effect on the first seed run after that.
page_inboxes = account.inboxes.where(channel_type: 'Channel::FacebookPage').to_a
instagram_inboxes = account.inboxes.where(channel_type: 'Channel::Instagram').to_a
email_inboxes = account.inboxes.where(channel_type: 'Channel::Email').to_a
# Chatwoot's WhatsApp channel, whichever provider it has (WhatsApp Cloud or 360dialog); Twilio's
# WhatsApp is Channel::TwilioSms, which is not attached here.
whatsapp_inboxes = account.inboxes.where(channel_type: 'Channel::Whatsapp').to_a
(page_inboxes + instagram_inboxes + whatsapp_inboxes + email_inboxes).each do |channel_inbox|
  attach_bot.call(channel_inbox)
end
# On the multi-client host the bot answers in every inbox the account has, of
# whatever kind (a WhatsApp or API inbox added later too): a client's whole
# dashboard is one assistant. The demo leaves other inboxes alone.
if ENV.fetch('BOT_ON_EVERY_INBOX', 'false') == 'true'
  account.inboxes.each do |any_inbox|
    attach_bot.call(any_inbox)
  end
end
if broker && attached_now.any?
  account.update!(custom_attributes: (account.custom_attributes || {}).merge(
    'inbox_core_bot_inboxes' => (attached_before + attached_now).uniq
  ))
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

(%w[inbox-core handoff draft-pending classifier-unavailable inbox-core-unavailable inbox-core-assigns inbox-core-routed automated] +
  category_labels +
  # The labels a Who answers row routes by: Chatwoot's Automation editor offers only labels the account has.
  category_labels.map { |name| "route-topic-#{name}" } +
  %w[money person unsure price].map { |name| "route-rule-#{name}" }).each do |title|
  account.labels.find_or_create_by!(title: title)
end

# Called "inbox-core drafts" until the console grew past drafts; an app seeded under that name is renamed, not duplicated.
app = DashboardApp.find_by(account: account, title: 'inbox-core settings') ||
      DashboardApp.find_or_initialize_by(account: account, title: 'inbox-core drafts')
app.title = 'inbox-core settings'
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
# assignee wins and nobody is notified twice. It also skips one labelled
# inbox-core-routed, which the service adds when a rule an administrator made
# for the hand-off's Who answers row (labelled route-topic-... or
# route-rule-...) assigns it, so that rule is the only one that does.
handoff_rule = AutomationRule.find_or_initialize_by(account: account, name: 'inbox-core hand-off')
on_call = User.find_by!(email: handoff_assignee_email) unless handoff_assignee_email.empty?
if on_call.nil?
  handoff_rule.destroy if handoff_rule.persisted?
else
  ([inbox] + page_inboxes + instagram_inboxes + whatsapp_inboxes + email_inboxes).each do |member_of|
    InboxMember.find_or_create_by!(user: on_call, inbox: member_of)
  end
  handoff_rule.update!(
    description: 'Assign a hand-off or a held draft nobody has to the person on call, so Chatwoot notifies them',
    event_name: 'conversation_opened',
    active: true,
    conditions: [
      { attribute_key: 'labels', filter_operator: 'equal_to', values: %w[handoff draft-pending], query_operator: 'AND' },
      { attribute_key: 'labels', filter_operator: 'not_equal_to', values: %w[inbox-core-assigns inbox-core-routed], query_operator: 'AND' },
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

# The console's entry in Chatwoot's Settings list; the other accounts' entries stay as they are.
DashboardEntry.set(account.id, console_url)

puts "CHATWOOT_ACCOUNT_ID=#{account.id}"
puts "CHATWOOT_INBOX_ID=#{inbox.id}"
puts "CHATWOOT_OTHER_INBOX_ID=#{other.id}" if test_fixtures
puts "CHATWOOT_WEBSITE_TOKEN=#{inbox.channel.website_token}"
puts "CHATWOOT_MESSENGER_INBOX_IDS=#{page_inboxes.map(&:id).join(',')}"
puts "CHATWOOT_INSTAGRAM_INBOX_IDS=#{instagram_inboxes.map(&:id).join(',')}"
puts "CHATWOOT_WHATSAPP_INBOX_IDS=#{whatsapp_inboxes.map(&:id).join(',')}"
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
