"""Bounded OpenAI Responses transport and price accounting for shadow evaluation."""
import json
import time
import urllib.error
import urllib.request

ENDPOINT='https://api.openai.com/v1/responses'
MAX_RESPONSE_BYTES=4*1024*1024
MAX_REQUEST_BYTES=1024*1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def send(payload, key, *, timeout_seconds=300):
    started=time.monotonic()
    result={'result':None,'failure':''}
    try:
        body=json.dumps(payload,ensure_ascii=False).encode()
        if len(body)>MAX_REQUEST_BYTES:raise ValueError('oversized_request')
        if not isinstance(key,str) or not key:raise ValueError('missing_credential')
        request=urllib.request.Request(ENDPOINT,data=body,method='POST',
            headers={'Authorization':'Bearer '+key,'Content-Type':'application/json'})
        opener=urllib.request.build_opener(NoRedirect())
        with opener.open(request,timeout=timeout_seconds) as response:
            raw=response.read(MAX_RESPONSE_BYTES+1)
        if len(raw)>MAX_RESPONSE_BYTES:raise ValueError('oversized_response')
        parsed=json.loads(raw)
        if not isinstance(parsed,dict):raise ValueError('invalid_response')
        result['result']=parsed
    except urllib.error.HTTPError as exc:
        # Do not read/log error bodies: they may echo source text or credentials.
        result['failure']='http_'+str(exc.code)
        exc.close()
    except (OSError,urllib.error.URLError):result['failure']='transport_error'
    except (ValueError,TypeError):result['failure']='invalid_request_or_response'
    result['elapsed_seconds']=time.monotonic()-started
    return result


def cost(usage):
    """USD from reported GPT-5.4 usage, not a confidence score or invoice."""
    if not isinstance(usage,dict):raise ValueError('usage_required')
    inp,out=usage.get('input_tokens'),usage.get('output_tokens')
    details=usage.get('input_tokens_details',{})
    if not isinstance(details,dict):raise ValueError('invalid_usage')
    cached=details.get('cached_tokens',0)
    if any(type(v) is not int or v<0 for v in (inp,out,cached)) or cached>inp:
        raise ValueError('invalid_usage')
    input_multiplier,output_multiplier=(2,1.5) if inp>272000 else (1,1)
    return ((inp-cached)*2.5+cached*.25)*input_multiplier/1e6 + out*15*output_multiplier/1e6


def reserve(payload):
    # UTF-8 bytes conservatively bound byte-level tokenizer input, plus envelope
    # overhead. Assume no cache discount and charge maximum permitted output.
    size=len(json.dumps(payload,ensure_ascii=False).encode())
    if size>MAX_REQUEST_BYTES:raise ValueError('oversized_request')
    maximum=payload.get('max_output_tokens')
    if type(maximum) is not int or not 0<maximum<=24000:raise ValueError('invalid_output_bound')
    return cost({'input_tokens':size+4096,'output_tokens':maximum})
