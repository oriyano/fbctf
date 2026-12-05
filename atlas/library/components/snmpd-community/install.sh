  command -v snmpd >/dev/null || { apt-get update -qq && apt-get install -y -qq snmpd >/dev/null; }
  cat > /etc/snmp/snmpd.conf <<CONF
agentAddress udp:161
rwcommunity $COMMUNITY default
sysDescr $SYS_DESCR
sysLocation $SYS_LOCATION
CONF
  chmod 600 /etc/snmp/snmpd.conf
  systemctl enable snmpd >/dev/null; systemctl restart snmpd 2>/dev/null || true
