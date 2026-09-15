#!/data/data/com.termux/files/usr/bin/bash
echo "--- py-dns ---"
timeout 20 python -c "import socket; print(socket.gethostbyname('broker.emqx.io'))"
echo "--- tcp-53 ---"
timeout 10 bash -c 'cat < /dev/null > /dev/tcp/8.8.8.8/53 && echo TCP-OK || echo TCP-FAIL'
echo "--- tcp-1883 ---"
timeout 15 bash -c 'cat < /dev/null > /dev/tcp/broker.emqx.io/1883 && echo MQTT-TCP-OK || echo MQTT-TCP-FAIL'
echo PROBE-DONE
