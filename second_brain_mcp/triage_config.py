"""Fail-closed triage configuration; credentials never enter status or repr."""
from dataclasses import dataclass
import hashlib
import os

@dataclass(frozen=True)
class TriageConfig:
    enabled: bool = False
    mode: str = 'preview'
    model: str = 'jev-1.13.0'
    policy_version: str = 'jev-project-v2'
    credential_fingerprint: str = ''
    error: str = ''
    concurrency: int = 4
    batch_size: int = 1
    token_budget: int = 1_000_000
    review_hours: int = 72
    scan_limit: int = 500
    scan_seconds: int = 900

    @classmethod
    def from_environment(cls):
        mode=os.environ.get('SECOND_BRAIN_TRIAGE_MODE','preview')
        model=os.environ.get('SECOND_BRAIN_TRIAGE_MODEL','jev-1.13.0')
        policy=os.environ.get('SECOND_BRAIN_TRIAGE_POLICY_VERSION','jev-project-v2')
        enabled=os.environ.get('SECOND_BRAIN_TRIAGE_ENABLED','0')=='1'
        budget_text=os.environ.get('SECOND_BRAIN_TRIAGE_TOKEN_BUDGET','1000000')
        budget=int(budget_text) if budget_text.isascii() and budget_text.isdecimal() else -1
        concurrency_text=os.environ.get('SECOND_BRAIN_TRIAGE_CONCURRENCY','4')
        batch_text=os.environ.get('SECOND_BRAIN_TRIAGE_BATCH_SIZE','1')
        concurrency=int(concurrency_text) if concurrency_text.isascii() and concurrency_text.isdecimal() else 0
        batch=int(batch_text) if batch_text.isascii() and batch_text.isdecimal() else 0
        valid=1<=concurrency<=4 and 1<=batch<=4 and 0<=budget<=100_000_000 and mode in {'preview','automatic'} and model in {'jev-1.13.0','jev-1.14.0'} and policy=='jev-project-v2'
        key=(os.environ.get('TYPESAFE_API_KEY','') or os.environ.get('TYPESAFE_AI_API_KEY',''))
        fingerprint=hashlib.sha256((key+'\0'+model+'\0'+policy).encode()).hexdigest() if key else ''
        return cls(enabled=enabled and valid,mode=mode if valid else 'preview',model=model if valid else 'jev-1.13.0',policy_version='jev-project-v2',credential_fingerprint=fingerprint,error='' if valid else 'invalid_config',token_budget=budget if valid else 1_000_000,concurrency=concurrency if valid else 4,batch_size=batch if valid else 1)
