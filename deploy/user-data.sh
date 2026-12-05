#!/bin/bash
exec > /var/log/gigglebitch-user-data.log 2>&1
set -x
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git
# sshd on 443 too — the muse vm egress proxy only reliably passes 443
grep -q "^Port 22" /etc/ssh/sshd_config || echo "Port 22" >> /etc/ssh/sshd_config
grep -q "^Port 443" /etc/ssh/sshd_config || echo "Port 443" >> /etc/ssh/sshd_config
systemctl restart ssh || systemctl restart sshd || true
# oz's ssh key, in addition to the ec2 key pair
mkdir -p /home/ubuntu/.ssh
cat >> /home/ubuntu/.ssh/authorized_keys <<'OZEOF'
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINIvlWDsYEUS486Bpeg303xV29fG1JBREYTdhiVMBJGT oz@FLYUSA-32
OZEOF
chmod 700 /home/ubuntu/.ssh
chmod 600 /home/ubuntu/.ssh/authorized_keys
chown -R ubuntu:ubuntu /home/ubuntu/.ssh
mkdir -p /home/ubuntu/gigglebitch-api
chown ubuntu:ubuntu /home/ubuntu/gigglebitch-api
echo USER_DATA_DONE
