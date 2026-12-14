# Keeps the demo's channel checks away from Meta. The demo bundle mounts this
# file into Chatwoot (v4.20.3) as an initializer (deploy/demo/compose.yaml).
#
# The checks (deploy/demo/smoke.py) send Chatwoot a Messenger or Instagram
# message the way Meta does, signed with the Meta app secret, from a sender id
# that starts with "inbox-core-check-". Meta's own ids are digits, so no person
# on Facebook or Instagram can have that id. For a contact with such an id,
# Chatwoot asks Meta nothing: the contact is named after the id instead of
# having its profile looked up, and the bot's replies are recorded in the
# conversation without being sent. Everything else, from the webhook's
# signature check to the bot's answer, runs as Chatwoot's own code.
#
# Every check's contact, on the website chat too, is named with that prefix.
# Chatwoot's automation rules assign no such conversation to anyone, so the
# seed's hand-off rule notifies nobody about a check (the service itself
# neither assigns nor alerts about one). A visitor who gives themselves such a
# name only quiets the alerts about their own conversation, which still waits
# in the dashboard.
#
# Each method replaced here is looked up when Chatwoot starts: if an upgrade
# renamed one, Chatwoot fails to start (and so the deploy fails) rather than
# send check traffic to Meta.
module InboxCoreCheckTraffic
  PREFIX = 'inbox-core-check-'.freeze

  def self.sender?(id)
    id.to_s.start_with?(PREFIX)
  end

  # Messages::Facebook::MessageBuilder looks the sender's Messenger profile up
  # on every message.
  module MessengerProfile
    private

    def contact_params
      return super unless InboxCoreCheckTraffic.sender?(@sender_id)

      { name: @sender_id.to_s, account_id: @inbox.account_id }
    end
  end

  # Instagram::MessageText and Instagram::Messenger::MessageText look the
  # sender's Instagram profile up on the contact's first message.
  module InstagramProfile
    def fetch_instagram_user(ig_scope_id)
      return super unless InboxCoreCheckTraffic.sender?(ig_scope_id)

      { 'name' => ig_scope_id.to_s, 'id' => ig_scope_id.to_s }.with_indifferent_access
    end
  end

  # SendReplyJob sends every reply on Messenger and Instagram.
  module Reply
    def perform(message_id)
      source_id = Message.find_by(id: message_id)&.conversation&.contact_inbox&.source_id
      return super unless InboxCoreCheckTraffic.sender?(source_id)

      Rails.logger.info("inbox-core channel check: message #{message_id} kept in Chatwoot, not sent to Meta")
    end
  end

  # AutomationRules::ActionService runs the seed's "inbox-core hand-off" rule,
  # whose assignment is what notifies the person on call.
  module RuleAssignment
    def assign_agent(agent_ids = [])
      return super unless InboxCoreCheckTraffic.sender?(@conversation&.contact&.name)

      Rails.logger.info("inbox-core channel check: conversation #{@conversation.display_id} not assigned")
    end
  end

  PATCHES = {
    'Messages::Facebook::MessageBuilder' => [MessengerProfile, :contact_params],
    'Instagram::MessageText' => [InstagramProfile, :fetch_instagram_user],
    'Instagram::Messenger::MessageText' => [InstagramProfile, :fetch_instagram_user],
    'SendReplyJob' => [Reply, :perform],
    'AutomationRules::ActionService' => [RuleAssignment, :assign_agent]
  }.freeze

  def self.install
    PATCHES.each do |name, (patch, method)|
      target = name.constantize
      # NameError when this Chatwoot no longer has the method.
      target.instance_method(method)
      target.prepend(patch) unless target.ancestors.include?(patch)
    end
  end
end

Rails.application.reloader.to_prepare { InboxCoreCheckTraffic.install }
