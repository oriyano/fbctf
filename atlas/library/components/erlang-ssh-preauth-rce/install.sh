  # UNTESTED sketch: verify on a real build before an event.
  if [ ! -x /opt/otp/bin/erl ]; then
    apt-get update -qq
    apt-get install -y -qq build-essential autoconf libncurses-dev libssl-dev curl openssh-client >/dev/null
    cd /tmp
    curl -fsSL -o otp.tgz "https://github.com/erlang/otp/releases/download/OTP-$OTP_VERSION/otp_src_$OTP_VERSION.tar.gz"
    tar xzf otp.tgz && cd "otp_src_$OTP_VERSION"
    ./configure --prefix=/opt/otp --without-javac --without-wx --without-odbc >/dev/null
    make -j"$(nproc)" >/dev/null && make install >/dev/null
    cd / && rm -rf /tmp/otp.tgz "/tmp/otp_src_$OTP_VERSION"
  fi
  mkdir -p /opt/erlang-sshd/keys
  [ -f /opt/erlang-sshd/keys/ssh_host_rsa_key ] || ssh-keygen -q -t rsa -N '' -f /opt/erlang-sshd/keys/ssh_host_rsa_key
  cat > /opt/erlang-sshd/sshd.escript <<ERL
#!/opt/otp/bin/escript
main(_) ->
    ok = ssh:start(),
    {ok, _} = ssh:daemon($PORT, [{system_dir, "/opt/erlang-sshd/keys"},
                                 {pwdfun, fun(_, _) -> false end},
                                 {auth_methods, "password"}]),
    receive stop -> ok end.
ERL
  chmod 755 /opt/erlang-sshd/sshd.escript
  chown -R "$RUN_AS": /opt/erlang-sshd
  cat > /etc/systemd/system/erlang-sshd.service <<UNIT
[Unit]
Description=Cargo tracking SSH service
After=network.target
[Service]
User=$RUN_AS
ExecStart=/opt/erlang-sshd/sshd.escript
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
  systemctl enable erlang-sshd >/dev/null
