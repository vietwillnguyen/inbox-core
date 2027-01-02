# Encrypts the sign-in tokens Chatwoot keeps for an email inbox connected with
# Google or Microsoft. Every inbox-core stack mounts this file into Chatwoot
# (v4.20.3) as an initializer, in the rails and sidekiq containers: the
# dashboard writes the tokens when the inbox is connected, and the jobs that
# fetch its mail read them and write the refreshed ones.
#
# Chatwoot encrypts an email inbox's IMAP and SMTP passwords with its Active
# Record encryption keys (app/models/channel/email.rb), but keeps the access
# and refresh tokens of a Gmail or Outlook inbox in provider_config, a jsonb
# column, in plain text: whoever reads the database or one of its backups
# could read that mailbox. This encrypts provider_config the same way, with
# the same keys, and only when those keys are configured, as Chatwoot's own
# encrypted columns are. The column then holds Active Record's encrypted
# message, itself a JSON object, so it stays valid jsonb.
#
# Rows written before it stay readable, since Chatwoot sets
# support_unencrypted_data (config/application.rb), and seed_installation.rb
# encrypts them in place. Chatwoot queries no email inbox by provider_config,
# so no query changes. WhatsApp's provider_config holds a token too, but
# Chatwoot looks WhatsApp inboxes up by it, so it is left as it is.
module InboxCoreEmailTokens
  def self.install
    return unless Chatwoot.encryption_configured?
    # Once Chatwoot encrypts the column itself, a second declaration would
    # encrypt the encrypted text again.
    return if Channel::Email.encrypted_attributes&.include?(:provider_config)

    Channel::Email.encrypts :provider_config
  end

  # encrypt_existing: encrypts in place every email inbox's tokens still in
  # plain text, and returns how many. An inbox with none (IMAP, or not yet
  # connected) is left alone.
  def self.encrypt_existing
    return 0 unless Channel::Email.encrypted_attributes&.include?(:provider_config)

    Channel::Email.find_each.count do |channel|
      next false if channel.provider_config.blank? || channel.encrypted_attribute?(:provider_config)

      channel.encrypt
      true
    end
  end
end

Rails.application.reloader.to_prepare { InboxCoreEmailTokens.install }
