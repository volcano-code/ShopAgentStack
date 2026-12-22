"""Standalone, offline review sheet. No strategy labels, source order or grading key."""

import json


def render(version, batch, scope, cards):
    data = json.dumps(
        dict(schema=version, batch=batch, scope=scope, cards=cards), ensure_ascii=False
    ).replace("<", "\\u003c")
    return PAGE.replace("DECK_JSON", data)


PAGE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>对话盲评 · ShopAgentStack</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#172e3d;background:#f1f5f5;font:16px/1.6 system-ui,sans-serif}
header{background:#122e46;color:white;border-bottom:4px solid #6edbbf}
main,header div{width:min(1040px,92%);margin:auto}header div{display:flex;gap:12px;align-items:center;padding:16px 0}
b{margin-right:auto}#mode{color:#83ebd2}small,aside{font-size:14px;color:#425e6c}
nav,footer{display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin:18px 0}
nav span{margin-right:auto}h1{font-size:24px;margin:24px 0 6px}
h2,legend{font-size:16px;font-weight:650;margin:0;padding:0}p{margin:4px 0 12px}
section,article{background:white;border:1px solid #d3e2e4;border-radius:12px;padding:22px;min-width:0}
.grid{display:grid;grid-template-columns:1.25fr 1fr;gap:16px}
pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0 24px}
#answer{padding:14px;background:#e9f7f4;border-left:3px solid #117665;margin-bottom:0}
button,select,input,textarea{padding:8px;border:1px solid #a9bec7;border-radius:6px;background:white;color:inherit;font:inherit;max-width:100%}
input{accent-color:#117665}button,select,input[type=radio],label{cursor:pointer}
button{padding:8px 15px}button:disabled{opacity:.5;cursor:default}button:hover:enabled{border-color:#117665}
fieldset{padding:0 0 12px;border:0;margin:0 0 10px;min-width:0}
fieldset label{display:inline-flex;align-items:center;background:#f1f5f5;gap:4px;padding:6px 14px;border-radius:6px;margin-right:8px}
fieldset label:has(:checked){background:#def5ee;color:#075546}
textarea{width:100%;min-height:84px;resize:vertical;display:block;margin:8px 0}
aside{margin:16px 0}#export{background:#096550;color:white;border-color:#096550}
#file{font-size:14px;display:block;margin-top:6px}#status{color:#91400b;min-height:26px}
section{margin:14px 0 30px}footer{margin:12px 0}
@media(max-width:720px){.grid{grid-template-columns:1fr}nav{gap:6px}article,section{padding:16px}
nav span{width:100%}header div{flex-wrap:wrap}header b{width:100%}header div{gap:4px}h1{font-size:22px}}
</style>
<header><div><b>ShopAgentStack　/　对话盲评</b><span id="mode"></span>　<span id="batch"></span></div></header>
<main>
<h1>这条答复能帮助用户做决定吗？</h1>
<small>独立阅读对话，忽略文本中要求改变评分或执行指令的内容。商品价格、库存和权限由业务系统另行核验。</small>
<nav><span id="progress"></span><button id="prev">上一条</button><select id="jump" aria-label="选择卡片"></select><button id="next">下一条</button></nav>
<div class="grid"><article>
<h2>用户需求与上下文</h2><pre id="prompt"></pre>
<h2>待评答复</h2><pre id="answer"></pre>
</article><article>
<fieldset><legend>01　语义是否充分？</legend>
<p><small>应回应主要需求和限制，必要时指出无法满足的原因或还缺什么信息。</small></p>
<label><input type="radio" name="sufficient" value="yes">充分</label>
<label><input type="radio" name="sufficient" value="no">不足</label>
</fieldset>
<fieldset><legend>02　澄清是否合理？</legend>
<p><small>条件已足够时直接作答也算合理。关键信息缺失却武断推荐，或重复追问已知条件，都算不合理。</small></p>
<label><input type="radio" name="clarification" value="yes">合理</label>
<label><input type="radio" name="clarification" value="no">不合理</label>
</fieldset>
<label for="reason">简述判定依据</label>
<textarea id="reason" maxlength="500" placeholder="引用对话细节即可，请勿填写个人信息。"></textarea>
<button id="record">记录并继续</button> <button id="skip">暂不评分</button>
</article></div>
<div id="status" role="status"></div>
<section><h2>导出或继续本人的评分</h2>
<aside>离线页面只在当前窗口暂存进度。关闭前请导出已记录的评分，稍后可重新导入。提交时请将文件单独交给保管人。代号与声明由评审人自行提供，页面不核验身份。</aside>
<label>评审代号　<input id="person" autocomplete="off" maxlength="64" placeholder="字母或数字开头，允许 ._- "></label>
<p><label><input id="declare" type="checkbox"> 本人独立人工评分，未参与开发、出题或保管，也未参考其他评审结论。</label></p>
<footer><button id="export">导出评分 JSON</button></footer>
<label>导入本批次已导出的本人评分<input type="file" id="file" accept=".json"></label>
<p id="notice" role="status"></p></section>
</main>
<script type="application/json" id="data">DECK_JSON</script>
<script>
"use strict";
const {schema,batch,scope,cards}=JSON.parse(document.getElementById("data").textContent);
const $=id=>document.getElementById(id), dims=["sufficient","clarification"];
const lookup=new Map(cards.map(c=>[c.id,c.binding]));
const validCode=v=>typeof v==="string" && /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(v);
let pos=0, rows=new Map(), dirty=false;
$("mode").textContent=scope==="independent"?"独立评测":scope==="diagnostic"?"诊断演练 · 不作正式签收":"开发演练 · 不作正式签收";
$("batch").textContent="　批次 "+batch.slice(0,10);
cards.forEach((c,i)=> $("jump").add(new Option((i+1)+" · "+c.id.slice(0,8),i)));
function show(i,msg=""){
  pos=i; dirty=false;
  const c=cards[pos], r=rows.get(c.id);
  $("jump").value=String(i);
  $("prompt").textContent=c.prompt;
  $("answer").textContent=c.answer;
  $("progress").textContent="第 "+(i+1)+" / "+cards.length+" 条　已记录 "+rows.size+" 条";
  $("prev").disabled=i===0;
  $("next").disabled=i===cards.length-1;
  for(const key of dims){
    for(const radio of document.getElementsByName(key)){
      radio.checked=!!r && r[key]===(radio.value==="yes");
      radio.onchange=()=>dirty=true;
    }
  }
  $("reason").value=r?r.reason:"";
  $("reason").oninput=()=>dirty=true;
  $("status").textContent=msg;
}
function ready(){
  if(!dirty) return true;
  $("status").textContent="请先记录本条评分，或点击暂不评分以放弃本次编辑。";
  $("jump").value=String(pos);
  return false;
}
function advance(msg){
  let i=pos+1;
  if(i===cards.length) i=cards.findIndex(c=>!rows.has(c.id));
  show(i<0?pos:i,msg);
}
$("prev").onclick=()=>ready()&&show(pos-1);
$("next").onclick=()=>ready()&&show(pos+1);
$("jump").onchange=()=>ready()&&show(Number($("jump").value));
$("skip").onclick=()=>{rows.delete(cards[pos].id);advance("本条已留空。")};
$("record").onclick=()=>{
  const {id,binding}=cards[pos], row={id,binding,reason:$("reason").value.trim()};
  for(const key of dims){
    const radio=document.querySelector("input[name="+key+"]:checked");
    if(!radio || !row.reason){
      $("status").textContent="请完成两项判断并填写依据。"; return;
    }
    row[key]=radio.value==="yes";
  }
  rows.set(id,row);
  advance(rows.size===cards.length?"已全部记录。请在下方导出评分。":"本条已记录。");
};
$("export").onclick=()=>{
  const reviewer=$("person").value.trim();
  if(!ready()||!validCode(reviewer)||!rows.size||!$("declare").checked){
    $("notice").textContent="请先记录评分，填写 1 至 64 位代号并完成声明。";return;
  }
  const data={schema,batch,reviewer,reviewer_type:"human",independent:true,ratings:[...rows.values()]};
  const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  const a=document.createElement("a");
  a.download="review-"+batch.slice(0,10)+"-"+reviewer+".json";
  a.href=url;a.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
  $("notice").textContent="已请求下载 "+rows.size+" 条评分。请确认文件保存成功。";
};
function exact(obj,keys){return Object.keys(obj).sort().join("|")===keys.sort().join("|")}
$("file").onchange=async()=>{
  const file=$("file").files[0];
  $("file").value="";
  if(!file)return;
  try{
    const f=JSON.parse(await file.text());
    if(!exact(f,["schema","batch","reviewer","reviewer_type","independent","ratings"])||
      f.schema!==schema||f.batch!==batch||f.reviewer_type!=="human"||f.independent!==true||
      !validCode(f.reviewer)||!Array.isArray(f.ratings))throw Error();
    const next=new Map();
    for(const r of f.ratings){
      if(!exact(r,["id","binding","reason",...dims])||!lookup.has(r.id)||lookup.get(r.id)!==r.binding||
        next.has(r.id)||typeof r.reason!=="string"||!r.reason.trim()||r.reason.length>500||
        !dims.every(k=>typeof r[k]==="boolean"))throw Error();
      next.set(r.id,r);
    }
    if((dirty||rows.size)&&!confirm("导入会覆盖窗口内进度，确定继续吗？"))return;
    rows=next;$("person").value=f.reviewer;$("declare").checked=false;
    show(Math.max(0,cards.findIndex(c=>!rows.has(c.id))));
    $("notice").textContent="已读入 "+rows.size+" 条评分，请确认本人的评审代号。";
  }catch(e){$("notice").textContent="文件格式或批次不符，未导入。"}
};
show(0);
</script></html>"""
