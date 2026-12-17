import json,os,requests
# 配置文件位置：默认 <仓库根>/monitor/api_docs/api_config.local.json（不入库），可用环境变量 CRUISE_API_CONFIG 指定
_ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_P=os.environ.get('CRUISE_API_CONFIG') or os.path.join(_ROOT,'monitor','api_docs','api_config.local.json')
_C=json.load(open(_P))
for _k,_e in (('social','SOCIAL_API_TOKEN'),('llm','LLM_API_TOKEN'),('tikhub','TIKHUB_API_TOKEN')):
    if os.environ.get(_e): _C.setdefault(_k,{})['token']=os.environ[_e]
for _k,_e in (('social','SOCIAL_API_BASE_URL'),('llm','LLM_API_BASE_URL')):
    if os.environ.get(_e): _C.setdefault(_k,{})['base_url']=os.environ[_e]
def S(kind):
    s=requests.Session(); s.headers['Authorization']='Bearer '+_C[kind]['token']; s.base=_C[kind]['base_url']; return s
