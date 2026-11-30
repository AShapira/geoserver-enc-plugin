"""Probe the manager from inside its container."""
import os
from urllib.request import urlopen


if __name__ == '__main__':
    port = int(os.environ.get('ENC_MANAGER_PORT', 18765))
    with urlopen(f'http://127.0.0.1:{port}/', timeout=5) as response:
        response.read(1)
