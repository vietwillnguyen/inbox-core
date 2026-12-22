# Helpers shared by seed_installation.rb and seed_account.rb. stack.sh and
# demo.sh run the three files as one script (cat), the hosted stack runs the
# installation seed once and the account seed once per client, each with this
# file in front; the definitions are the same either way.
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
