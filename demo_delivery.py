"""Offline demo of the real bot delivery-state component. No network or credentials."""
import tempfile
from pathlib import Path
from bot import Store

def main():
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / 'demo.sqlite3')
        key='demo-release:demo-channel:menu'
        assert store.delivery(key) is None
        store.mark(key,'sent','Synthetic successful delivery')
        print('Recorded delivery:',store.delivery(key))
        assert store.delivery(key) == 'sent'
        print('The scheduler can use this record to prevent duplicate delivery.')
        store.db.close()

if __name__=='__main__': main()
