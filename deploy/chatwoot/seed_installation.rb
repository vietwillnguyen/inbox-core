# The installation's seed: what Chatwoot has once, whatever number of clients
# (accounts) it holds. Idempotent, run with `rails runner -` in the rails
# container, with seed_common.rb in front. Made-up names only.
#
# The hosted stack (deploy/hosted) runs it once, and seed_account.rb once per
# client. The demo (stack.sh, demo.sh) runs both as one script, so one
# person is the super admin and the account's administrator, as before.
#
# Settings, each off unless named:
#   SUPER_ADMIN_EMAIL, SUPER_ADMIN_PASSWORD, SUPER_ADMIN_NAME
#                           the installation's super admin (CHATWOOT_ADMIN_EMAIL
#                           and CHATWOOT_ADMIN_PASSWORD when those are not set;
#                           the name defaults to "<ORG_NAME> Admin"). Created
#                           once; a password changed since is never reset here.
#   FB_APP_ID, FB_APP_SECRET, FB_VERIFY_TOKEN, FACEBOOK_API_VERSION
#                           the Meta app for Messenger (docs/messenger.md). Chatwoot
#                           v4.20.3 reads these from its installation config, not
#                           the environment, once the database is prepared
#                           (lib/global_config_service.rb), so the seed writes
#                           them there on every run.
#   INSTAGRAM_CONFIGURATION_ID (Unified Login) or INSTAGRAM_APP_ID (Instagram
#   Login), with INSTAGRAM_APP_SECRET, INSTAGRAM_VERIFY_TOKEN,
#   INSTAGRAM_UNIFIED_APP_ID, INSTAGRAM_UNIFIED_APP_SECRET,
#   INSTAGRAM_API_VERSION   Instagram direct messages (docs/instagram.md).
#   GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET
#                           the Google client for Gmail inboxes (docs/chatwoot.md);
#                           "Sign in with Google" stays off.
#   MAILER_SENDER_EMAIL     the sender Chatwoot's email goes out as. The Resend
#                           SMTP settings themselves are environment variables
#                           of the Chatwoot containers (SMTP_*), which no seed
#                           can write.
#   PRODUCT_NAME, PRODUCT_LOGO_URL, BRAND_URL, BRAND_NAME
#                           the product's name and logo on the dashboard and its
#                           sign-in page; BRAND_NAME is the name in Chatwoot's
#                           emails (ORG_NAME, else the worked example's, when not
#                           set). An empty PRODUCT_LOGO_URL puts Chatwoot's own
#                           back. seed_account.rb hides the widget's "Powered by"
#                           line per account.
# Account sign-up is always turned off.
# Email inboxes' sign-in tokens from before email_tokens.rb are encrypted in place.
# The seed stops, before changing anything, if Chatwoot has no Active Record
# encryption keys.

# Chatwoot's Active Record encryption keys, checked before anything is changed.
# The sign-in tokens of Gmail and Outlook inboxes are encrypted with them
# (email_tokens.rb, an initializer in every inbox-core stack), and would be kept
# in plain text without them; Instagram's Unified Login keeps the sign-in it is
# finishing encrypted and refuses to start one without them
# (app/services/instagram/unified_login_service.rb).
unless Chatwoot.encryption_configured?
  raise "The seed needs Chatwoot's Active Record encryption keys (ACTIVE_RECORD_ENCRYPTION_*), which " \
        "stack.sh up, demo.sh up and inbox-core-host add to their secrets: without them email inboxes' " \
        'sign-in tokens would be kept in plain text, and Instagram Unified Login cannot sign in'
end

super_admin_email = ENV['SUPER_ADMIN_EMAIL'].presence || ENV.fetch('CHATWOOT_ADMIN_EMAIL')
super_admin_password = ENV['SUPER_ADMIN_PASSWORD'].presence || ENV.fetch('CHATWOOT_ADMIN_PASSWORD')
org_name = ENV.fetch('ORG_NAME', 'Brambleford Tool Library')
super_admin_name = ENV['SUPER_ADMIN_NAME'].presence || "#{org_name} Admin"
brand_name = ENV['BRAND_NAME'].presence || org_name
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

# The super admin, who signs in to Super Admin and owns no client's account
# unless the demo's combined run makes the same person its administrator.
super_admin = person(super_admin_email, super_admin_password, super_admin_name, 'SuperAdmin')

# A client cannot make an account in Chatwoot's sign-up page: accounts are made
# by seed_account.rb only.
install_settings('ENABLE_ACCOUNT_SIGNUP' => 'false')
install_settings('MAILER_SENDER_EMAIL' => ENV['MAILER_SENDER_EMAIL']) if ENV['MAILER_SENDER_EMAIL'].present?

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
                 'BRAND_NAME' => brand_name,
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
end

# Email inboxes' sign-in tokens written before email_tokens.rb, encrypted in place.
InboxCoreEmailTokens.encrypt_existing
