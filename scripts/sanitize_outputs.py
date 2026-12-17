#!/usr/bin/env python3
"""Post-process generated sentinel outputs: drop URL cols, strip URLs/forbidden terms."""
import sys,re,shutil,openpyxl
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
from sanitize_lib import clean
DROP={'rep_url','url','链接','来源链接','截图','截图链接','页面链接'}
HDR={'case_id':'工单号','event_id':'事件编号','created_at':'建档时间','updated_at':'更新时间','risk_level':'风险等级','brand':'品牌','category':'大类','subtype':'子类','problem_type':'问题类型','ship':'船舶','route':'航线','product':'产品','voyage':'航次','platforms':'平台','rep_text':'代表内容','rep_date':'代表内容日期','dept':'责任部门','owner':'负责人','progress':'进度','verification':'核实结果','ai_verification':'真伪初判','measures':'处理措施','follow_up':'跟踪','heat_change':'热度变化','id':'序号','ts':'时间','actor':'处理人','action':'动作','note':'备注','alert_id':'预警编号','level':'等级','reason':'原因','channel':'渠道','send_status':'发送状态'}
def xlsx(p):
    wb=openpyxl.load_workbook(p)
    for ws in wb:
        hdr=[c.value for c in ws[1]]
        for i in range(len(hdr),0,-1):
            if hdr[i-1] in DROP: ws.delete_cols(i)
        for row in ws.iter_rows():
            for c in row:
                c.hyperlink=None
                if isinstance(c.value,str):
                    c.value=HDR.get(c.value,c.value) if c.row==1 else clean(c.value)
    wb.save(p)
def html(p):
    t=Path(p).read_text('utf8'); Path(p).write_text(clean(t),'utf8')
if __name__=='__main__':
    files=sys.argv[1:]
    if not files:
        root=Path(__file__).resolve().parents[1]
        for pat in ('sentinel/reports/*','sentinel/web/*.html','weekly/*.xlsx','weekly/*.html','report/*.xlsx'):
            files += [str(x) for x in root.glob(pat) if x.suffix.lower() in {'.xlsx','.html'}]
    for f in files:
        (xlsx if f.endswith('.xlsx') else html)(f); print('sanitized',f)
