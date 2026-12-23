# Deletes one client's Chatwoot account and the people who belonged to nothing
# else, run with `rails runner -` by deploy/hosted/inbox-core-host remove.
#   ACCOUNT_ID   the account's id, as the account seed printed it
# A super admin is never deleted, and neither is a person of another account.
# Prints ACCOUNT_DESTROYED=true when it is done.
# seed_common.rb comes first (DashboardEntry): the account's console entry goes with it.
DashboardEntry.set(ENV.fetch('ACCOUNT_ID'), nil)
account = Account.find_by(id: ENV.fetch('ACCOUNT_ID'))
if account
  users = account.users.to_a
  # Chatwoot removes an account's conversations, contacts and inboxes with it,
  # in background jobs; the memberships go now, so the check below sees them gone.
  account.destroy!
  AccountUser.where(account_id: account.id).delete_all
  users.each do |user|
    next if user.type == 'SuperAdmin'

    user.destroy! if AccountUser.where(user_id: user.id).none?
  end
end
puts 'ACCOUNT_DESTROYED=true'
