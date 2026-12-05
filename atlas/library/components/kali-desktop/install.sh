  apt-get update -qq
  apt-get install -y -qq "$METAPACKAGE" kali-desktop-xfce tigervnc-standalone-server novnc websockify dbus-x11 >/dev/null
  id "$USER" >/dev/null 2>&1 || useradd -m -s /bin/zsh -G sudo "$USER"
  echo "$USER:$PASSWORD" | chpasswd
  install -d -o "$USER" -g "$USER" "/home/$USER/.vnc"
  printf '#!/bin/sh\nexec startxfce4\n' > "/home/$USER/.vnc/xstartup"; chmod 755 "/home/$USER/.vnc/xstartup"
  chown "$USER": "/home/$USER/.vnc/xstartup"
  cat > /etc/systemd/system/atlas-vnc.service <<UNIT
[Unit]
Description=Atlas Kali desktop (VNC on localhost:5901)
After=network.target
[Service]
User=$USER
ExecStart=/usr/bin/vncserver :1 -fg -localhost yes -SecurityTypes None -geometry 1600x900
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
  cat > /etc/systemd/system/atlas-novnc.service <<UNIT
[Unit]
Description=Atlas Kali desktop over noVNC (port 6080)
After=atlas-vnc.service
[Service]
ExecStart=/usr/bin/websockify --web /usr/share/novnc 6080 localhost:5901
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
  systemctl enable atlas-vnc atlas-novnc >/dev/null
