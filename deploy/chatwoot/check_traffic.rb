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
# A WhatsApp check comes from a phone number in the range reserved for fiction
# (+1 202 555 0100 to 0199), whose profile name starts with the same prefix. Such a
# number is no customer's, and the bot's replies to it are kept in Chatwoot,
# unsent, as the Reply patch below does; a customer who only gives themselves
# such a profile name is still sent every reply.
#
# Every check's contact, on the website chat too, is named with that prefix.
# Chatwoot assigns no such conversation to anyone: not by an automation rule
# (the seed's hand-off rule), and not by the inbox's auto-assignment to an
# agent online, in either of Chatwoot's ways of doing it. So no assignment
# notification is sent about a check (the service itself neither assigns nor
# alerts about one). A visitor who gives themselves such a name only quiets
# the alerts about their own conversation, which still waits, unassigned, in
# the dashboard.
#
# Each method replaced here is looked up when Chatwoot starts: if an upgrade
# renamed one, Chatwoot fails to start (and so the deploy fails) rather than
# send check traffic to Meta or assign it to someone.
module InboxCoreCheckTraffic
  PREFIX = 'inbox-core-check-'.freeze

  def self.sender?(id)
    id.to_s.start_with?(PREFIX)
  end

  def self.conversation?(conversation)
    sender?(conversation&.contact&.name)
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

  WHATSAPP_CHECK_NUMBER = /\A\+?120255501\d\d\z/

  # A WhatsApp check's number: in the fictional range, and named as a check.
  def self.whatsapp_check?(conversation)
    source_id = conversation&.contact_inbox&.source_id.to_s
    conversation?(conversation) && source_id.match?(WHATSAPP_CHECK_NUMBER)
  end

  # SendReplyJob sends every reply on Messenger, Instagram and WhatsApp.
  module Reply
    def perform(message_id)
      conversation = Message.find_by(id: message_id)&.conversation
      source_id = conversation&.contact_inbox&.source_id
      return super unless InboxCoreCheckTraffic.sender?(source_id) || InboxCoreCheckTraffic.whatsapp_check?(conversation)

      Rails.logger.info("inbox-core channel check: message #{message_id} kept in Chatwoot, not sent to Meta")
    end
  end

  # AutomationRules::ActionService runs the seed's "inbox-core hand-off" rule and
  # a row's rule, whose assignment is what notifies the person on call. A rule
  # that assigns a team hands the conversation to an online team member, so it
  # is stopped like one that assigns an agent.
  module RuleAssignment
    def assign_agent(agent_ids = [])
      return super unless InboxCoreCheckTraffic.conversation?(@conversation)

      Rails.logger.info("inbox-core channel check: conversation #{@conversation.display_id} not assigned")
    end
  end

  module RuleTeamAssignment
    def assign_team(team_ids = [])
      return super unless InboxCoreCheckTraffic.conversation?(@conversation)

      Rails.logger.info("inbox-core channel check: conversation #{@conversation.display_id} not assigned to a team")
    end
  end

  # Conversation's AutoAssignmentHandler decides whether the inbox's
  # auto-assignment runs as a conversation opens (assignment V1, and the job
  # assignment V2 enqueues).
  module OpenAssignment
    private

    def should_run_auto_assignment?
      return false if InboxCoreCheckTraffic.conversation?(self)

      super
    end
  end

  # AutoAssignment::AssignmentService is assignment V2's job, which assigns
  # every open, unassigned conversation in the inbox to an available agent.
  module BulkAssignment
    private

    def assignable?(conversation)
      return false if InboxCoreCheckTraffic.conversation?(conversation)

      super
    end
  end

  PATCHES = [
    ['Messages::Facebook::MessageBuilder', MessengerProfile, :contact_params],
    ['Instagram::MessageText', InstagramProfile, :fetch_instagram_user],
    ['Instagram::Messenger::MessageText', InstagramProfile, :fetch_instagram_user],
    ['SendReplyJob', Reply, :perform],
    ['AutomationRules::ActionService', RuleAssignment, :assign_agent],
    ['AutomationRules::ActionService', RuleTeamAssignment, :assign_team],
    ['Conversation', OpenAssignment, :should_run_auto_assignment?],
    ['AutoAssignment::AssignmentService', BulkAssignment, :assignable?]
  ].freeze

  def self.install
    PATCHES.each do |name, patch, method|
      target = name.constantize
      # NameError when this Chatwoot no longer has the method.
      target.instance_method(method)
      target.prepend(patch) unless target.ancestors.include?(patch)
    end
  end
end

Rails.application.reloader.to_prepare { InboxCoreCheckTraffic.install }
