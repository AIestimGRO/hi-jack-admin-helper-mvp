"""Separate exclusive worker; no Telegram token, no direct Telegram polling."""
import fcntl
import logging
import os
import time
from .core import Settings,Store
from .agent_models import catalog,enabled
from .agent_runtime import MissionDesk
from .agent_tools import DomainTools
from .ai import OpenAIAnalyzer
from .foundation_health import pulse,notify_systemd

def main():
    logging.basicConfig(level=logging.INFO)
    s=Settings.from_env()
    if not enabled() or not s.ai_enabled or not s.sending_enabled: raise RuntimeError("Agent worker disabled")
    profiles=catalog()
    fd=os.open(str(s.database_path)+".agent-worker.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        store=Store(s.database_path)
        desk=MissionDesk(s,store)
        tools=DomainTools(s,store)
        ai=OpenAIAnalyzer(model=profiles["fast"].model,base_url=s.ai_base_url or None,api_key=os.getenv("HJOPS_AI_API_KEY") or None)
        desk.recover()
        from .jackclub import report_facts
        from . import owner_telegram_reads
        report_facts.recover(store)
        pulse(store.conn,"agent_runtime","ready")
        notify_systemd("READY=1")
        while True:
            try:
                pulse(store.conn,"agent_runtime","working")
                owner_work = owner_telegram_reads.run_one(s,store)
                if not report_facts.run_one(store,tools,desk,ai.client) and not desk.run_one(ai.client,tools) and not owner_work:
                    pulse(store.conn,"agent_runtime","idle")
                    time.sleep(2)
            except Exception as exc:
                logging.warning("Agent worker loop: %s",type(exc).__name__)
                time.sleep(5)
    finally:
        os.close(fd)

if __name__=="__main__": main()
