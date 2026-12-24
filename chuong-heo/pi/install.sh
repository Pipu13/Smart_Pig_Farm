#!/bin/bash
# Cài dashboard chuồng heo trên Raspberry Pi OS và cho tự chạy khi bật nguồn.
# Chạy bằng user thường:  bash install.sh
set -euo pipefail
if [ "$(id -u)" = 0 ]; then echo "Hãy chạy bằng user thường: bash install.sh (không thêm sudo)"; exit 1; fi
DIR="$(cd "$(dirname "$0")" && pwd)"
case "$DIR" in *" "*) echo "Đường dẫn thư mục không được có dấu cách: $DIR"; exit 1;; esac

sudo apt-get update
sudo apt-get install -y python3-aiohttp python3-serial python3-sklearn python3-pandas
sudo usermod -aG dialout "$USER"

echo "Đang train model trên Pi..."
(cd "$DIR" && python3 train.py)

sudo tee /etc/systemd/system/chuong-heo.service >/dev/null <<UNIT
[Unit]
Description=Dashboard chuong heo
After=network.target

[Service]
User=$USER
SupplementaryGroups=dialout
WorkingDirectory=$DIR
ExecStart=/usr/bin/python3 $DIR/server.py
Environment=PYTHONUNBUFFERED=1
# Bỏ dấu # nếu Pi cắm nhiều thiết bị USB Serial:
# Environment=BARN_PORT=/dev/ttyACM0
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable chuong-heo
sudo systemctl restart chuong-heo

echo
echo "Xong. Mở trên điện thoại hoặc máy tính cùng mạng:"
echo "  http://$(hostname -I | awk '{print $1}'):8080"
echo "  http://$(hostname).local:8080"
echo "Xem log:  journalctl -u chuong-heo -f"
