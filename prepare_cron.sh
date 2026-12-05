#!/bin/bash

# Scheduling targets (Europe/Paris local time, every day):
#   - morning window:   05:00 - 09:00  -> cron hours 5-8
#   - evening window:   16:00 - 19:00  -> cron hours 16-18
# CRON_TZ makes cron interpret the schedule in French time regardless of
# server timezone and DST (Europe/Paris is UTC+1 in winter, UTC+2 in summer).
SCRIPT_DIR="$( dirname -- "$( readlink -f -- "$0"; )"; )"
PYTHON_BIN="$( command -v python3 )"
CRON_LINE="*/10 5-8,16-18 * * * $PYTHON_BIN $SCRIPT_DIR/calculateRouteNow.py >> /tmp/cronlog 2>&1"

# Check if crontab is available
if ! command -v crontab &> /dev/null; then
    echo "crontab is not installed. Installing cronie..."

    # Install cronie package (contains crontab)
    sudo yum install -y cronie

    echo "crontab is now installed. Pushing new cron job..."
    #echo new cron into cron file
    { echo "CRON_TZ=Europe/Paris"; echo "$CRON_LINE"; } > mycron
    #install new cron file
    crontab mycron
    rm mycron

    # Enable and start the cron service
    sudo systemctl enable crond
    sudo systemctl start crond

    echo "crontab installed and cron service started."
else
    echo "crontab is already installed. Only pushing new cron job"
    #echo new cron into cron file
    { echo "CRON_TZ=Europe/Paris"; echo "$CRON_LINE"; } > mycron
    #install new cron file
    crontab mycron
    rm mycron
    # Enable and start the cron service
    sudo systemctl enable crond
    sudo systemctl restart crond

    echo "crontab installed and cron service started."
fi

echo "--Now preparing python env..."

# Check for Python 3
if command -v python3 &> /dev/null; then
    echo "Python 3 is already installed: $(python3 --version)"
else
    echo "Python 3 is not installed."
    sudo yum install -y python3
fi

# Check for pip3
if command -v pip3 &> /dev/null; then
    echo "pip3 is already installed: $(pip3 --version)"
else
    echo "pip3 is not installed. Attempting to install..."
    sudo yum install -y python3-pip
fi

echo "Installing requirements"
pip3 install -r "$SCRIPT_DIR/requirements.txt"
