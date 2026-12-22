# Takes one person out of a client's Chatwoot account, run with `rails runner -`
# by deploy/hosted/inbox-core-host once a change of administrator has passed its
# gate (or to undo a refused one), so a refused change never costs anyone their sign-in.
#   ACCOUNT_ID    the account's id, as the account seed printed it
#   PERSON_EMAIL  the person
#   BECOMES       what they stay as in this account: agent, or none (the default)
# A super admin is never touched. A person left in no account is deleted.
account = Account.find_by(id: ENV.fetch('ACCOUNT_ID'))
person = User.find_by(email: ENV.fetch('PERSON_EMAIL').downcase)
if account && person && person.type != 'SuperAdmin'
  membership = AccountUser.find_by(account: account, user: person)
  if ENV.fetch('BECOMES', 'none') == 'agent'
    membership&.update!(role: :agent)
  elsif membership
    membership.destroy!
    InboxMember.where(user: person, inbox: account.inboxes).destroy_all
    person.destroy! if AccountUser.where(user: person).none?
  end
end
puts 'ACCOUNT_ADMIN_CHANGED=true'
