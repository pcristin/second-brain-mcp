"""Pinned TypeSafe Choice client with strict validation and bounded failures."""
from __future__ import annotations
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
import socket
import urllib.error
import urllib.request

ENDPOINT='https://api.typesafe.ai/v1/systemone'
MAX_RESPONSE_BYTES=1024*1024

class TypeSafeError(Exception):
    def __init__(self,code:str,retry_after_seconds:int|None=None,*,detail:str=''):
        self.code=code
        self.retry_after_seconds=retry_after_seconds
        self.detail=detail
        super().__init__(code)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def _http_transport(url,body,headers,timeout):
    opener=urllib.request.build_opener(NoRedirect())
    request=urllib.request.Request(url,data=body,headers=headers,method='POST')
    try:
        with opener.open(request,timeout=timeout) as response:
            return response.status,dict(response.headers),response.read(MAX_RESPONSE_BYTES+1)
    except urllib.error.HTTPError as error:
        # Error bodies may contain echoed private state. Never read or expose them.
        return error.code,dict(error.headers),b''


def _retry_after(headers):
    value=next((v for k,v in headers.items() if k.lower()=='retry-after'),'')
    try:
        seconds=int(value)
    except (ValueError,TypeError):
        try:
            date=parsedate_to_datetime(value)
            if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
            seconds=math.ceil((date-datetime.now(timezone.utc)).total_seconds())
        except (ValueError,TypeError,OverflowError):
            return None
    return max(0,seconds)


def _number(value):
    return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and 0<=value<=1


def _valid_probability_mass(distribution):
    values = list(distribution.values())
    delta = abs(math.fsum(values) - 1)
    if delta <= 1e-6:
        return True
    # Observed Jev wire values on the hundredths grid can sum to .99, e.g.
    # [0.93, 0, 0.01, 0.05]. Allow only one hundredth of aggregate discrepancy
    # on that grid. Never renormalize: all downstream gates use original scores.
    return (delta <= .01 + 1e-12
            and all(abs(value * 100 - round(value * 100)) <= 1e-9 for value in values))


def validate_result(result:dict,questions:dict,model:str)->dict:
    detail='response_contract'
    try:
        if result['model']!=model or not isinstance(result['answers'],dict) or set(result['answers'])!=set(questions):
            raise ValueError()
        detail='usage_contract';usage=result['usage']
        if not isinstance(usage,dict) or not isinstance(usage['input_tokens'],int) or isinstance(usage['input_tokens'],bool) or usage['input_tokens']<0:
            raise ValueError()
        for qid,question in questions.items():
            detail='answer_contract'
            answer=result['answers'][qid]
            distribution=answer['probabilities']
            if answer['type']!='choice' or not isinstance(distribution,dict) or set(distribution)!=set(question['criteria']):
                raise ValueError()
            detail='probability_range'
            if not _number(answer['confidence']) or not all(_number(v) for v in distribution.values()):
                raise ValueError()
            detail='probability_mass'
            if not _valid_probability_mass(distribution):
                raise ValueError()
            detail='selected_choice'
            if answer['choice'] not in distribution or distribution[answer['choice']]<max(distribution.values())-1e-10:
                raise ValueError()
        return result
    except (KeyError,TypeError,ValueError,AttributeError):
        raise TypeSafeError('invalid_response',detail=detail) from None


class TypeSafeHttpClient:
    def __init__(self,*,api_key:str|None=None,model:str='jev-1.13.0',timeout_seconds:int=10,transport=None,long_context:bool=False):
        self._api_key=api_key if api_key is not None else (os.environ.get('TYPESAFE_API_KEY','') or os.environ.get('TYPESAFE_AI_API_KEY',''))
        self.model=model; self.timeout_seconds=timeout_seconds
        self.transport=transport or _http_transport
        self.long_context=long_context

    def evaluate(self,state:dict | str,questions:dict)->dict:
        if not self._api_key:
            raise TypeSafeError('not_configured')
        if self.model not in {'jev-1.13.0', 'jev-1.14.0'} or not isinstance(questions,dict) or not questions or len(questions)>20:
            raise TypeSafeError('invalid_response')
        for question in questions.values():
            if not isinstance(question,dict) or question.get('type')!='choice' or not isinstance(question.get('criteria'),dict) or not 2<=len(question['criteria'])<=255:
                raise TypeSafeError('invalid_response')
        body=json.dumps({'state':state,'model':self.model,'questions':questions},
                        ensure_ascii=False, allow_nan=False,
                        separators=(',', ':') if self.long_context else None).encode()
        headers={'Authorization':'Bearer '+self._api_key,'Content-Type':'application/json'}
        if self.long_context:headers['TypeSafe-Danger-Zone-Long-Context']='true'
        try:
            status,response_headers,raw=self.transport(ENDPOINT,body,headers,self.timeout_seconds)
        except (OSError,TimeoutError,urllib.error.URLError,socket.timeout):
            raise TypeSafeError('transient') from None
        if 300<=status<400:raise TypeSafeError('redirect')
        if status in {401,403}:raise TypeSafeError('auth')
        if status==429:raise TypeSafeError('rate_limit',_retry_after(response_headers))
        if status>=500 or status in {408,425}:raise TypeSafeError('transient',_retry_after(response_headers))
        if status!=200:raise TypeSafeError('invalid_response',detail='http_status_'+str(status))
        if len(raw)>MAX_RESPONSE_BYTES:raise TypeSafeError('invalid_response',detail='response_size')
        try:
            result=json.loads(raw)
        except (ValueError,UnicodeError,TypeError):
            raise TypeSafeError('invalid_response',detail='invalid_json') from None
        return validate_result(result,questions,self.model)
