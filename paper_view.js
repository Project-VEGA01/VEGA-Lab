'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const data = JSON.parse($('paper-data').textContent);
  const names = {S1:'S1 · Six-chart reversal', S2:'S2 · EMA 200', Custom:'My rules', Python:'Python strategy'};
  const help = {
    S1:'Six-chart reversal. A call needs all five checks. The opposite pattern must also confirm before selling.',
    S2:'EMA 200 crossover. Set how far the index must close past the average and how long a weak cross can wait.',
    Custom:'Edit this example or write your own rules. Use both strategies as inputs if you like.',
    Python:'Using the signals from your selected Python file. Edit the file and rebuild this report to change them.'
  };
  const drafts = {};
  const keys = Object.keys(Paper.settings);
  const decimal = amount => (amount / 100).toFixed(2);
  const sign = amount => (amount>0?'+':'')+decimal(amount);
  const color = n => n>0?'up':n<0?'down':'';
  function create(tag, text) {
    const el=document.createElement(tag);
    el.textContent=text;
    return el;
  }
  function svg(tag, attrs, text) {
    const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
    for (const [name,v] of Object.entries(attrs)) node.setAttribute(name,v);
    if (text!==undefined) node.textContent=text;
    $('plot').append(node);
  }
  function download(name, type, text) {
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([text],{type})); a.download=name;
    a.click(); setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  $('replay').hidden=!data.replay;
  data.sessions.forEach((s,i)=>{
    const opt=create('option',s.name);
    opt.value=i; $('session').append(opt);
  });
  const hasPython=!!data.sessions[0].custom;
  if(hasPython){
    const btn=create('button','Python');
    btn.dataset.id='Python'; $('tabs').append(btn);
  }
  let active, result, baseline;
  function draft(){
    const config=Object.fromEntries(keys.map(k=>[k,$(k).value]));
    return {source:$('rules').value,config};
  }
  function pick(id,reset=false){
    if(active && !reset) drafts[active]=draft();
    active=id;
    const saved=reset?null:drafts[active];
    $('rules').value=saved?.source ?? Paper.defaults[active] ?? '';
    for(const key of keys) $(key).value=saved?.config[key] ?? Paper.settings[key];
    $('description').textContent=help[id];
    $('edit').hidden=id==='Python';
    for(const button of $('tabs').children) button.setAttribute('aria-pressed',String(button.dataset.id===active));
    reveal();
    run();
  }
  function reveal(){
    const code=$('rules').value.toLowerCase();
    $('body-label').hidden=active==='Python' || !(active==='S1'||active==='Custom'||code.includes('s1_'));
    $('s2-options').hidden=active==='Python' || !(active==='S2'||active==='Custom'||code.includes('s2_'));
  }
  function dirty(){
    reveal();
    $('message').textContent='Changes pending. Run the test to update the results.';
  }
  function checkedDraft(){
    const {source,config}=draft();
    for(const key of ['fee','slip']){
      if(!$(key).checkValidity()) throw Error('Enter costs between 0 and 10 with up to two decimal places.');
      config[key]=Number(config[key]);
    }
    return {source,config};
  }
  function run(){
    try{
      const session=data.sessions[Number($('session').value)];
      const {source,config}=checkedDraft();
      const test=Paper.run(session,source,config,active==='Python');
      baseline=result?.session===session?result.test.trace.at(-1).net:null;
      result={session,test,name:names[active],config};
      $('message').textContent='';
      $('frame').max=session.rows.length-1;
      $('frame').value=$('frame').max;
      render();
      return true;
    }catch(error){
      $('message').textContent=error.message+' Previous results are unchanged.';
      return false;
    }
  }
  function chart(){
    const graph=$('plot');
    const w=graph.clientWidth, h=graph.clientHeight;
    if(!w||!h||!result) return;
    graph.replaceChildren();
    graph.setAttribute('viewBox','0 0 '+w+' '+h);
    const i=Number($('frame').value);
    const rows=result.session.rows.slice(0,i+1);
    const top=Math.max(...rows.map(r=>Math.max(r.high,r.ema200)));
    const bottom=Math.min(...rows.map(r=>Math.min(r.low,r.ema200)));
    const span=Math.max(1,top-bottom), step=(w-54)/Math.max(rows.length,12);
    const x=n=>(n+.5)*step+2, y=v=>24+(top-v)/span*(h-68);
    const label={fill:'#aabacc','font-size':11,'font-family':'Consolas, monospace'};
    for(let grid=0;grid<=4;grid++){
      const price=bottom+grid*span/4;
      svg('line',{x1:0,y1:y(price),x2:w-45,y2:y(price),stroke:'#233244'});
      svg('text',{x:w-1,y:y(price)+4,...label,'text-anchor':'end'},price.toFixed(1));
    }
    const frequency=Math.max(1,Math.ceil(67/step));
    rows.forEach((r,n)=>{
      const c=r.close>=r.open?'#55dfb5':'#ff948b';
      svg('line',{x1:x(n),x2:x(n),y1:y(r.high),y2:y(r.low),stroke:c});
      const width=Math.max(1,Math.min(16,step*.71));
      svg('rect',{x:x(n)-width/2,y:y(Math.max(r.open,r.close)),width,height:Math.max(1,Math.abs(y(r.open)-y(r.close))),fill:c});
      if(n%frequency===0)svg('text',{x:Math.max(17,x(n)),y:h-4,...label,'text-anchor':'middle'},r.time);
    });
    svg('polyline',{points:rows.map((r,n)=>x(n)+','+y(r.ema200)).join(' '),fill:'none',stroke:'#f5cb79','stroke-width':1.6});
    result.test.fills.filter(f=>f.bar<=i).forEach(f=>{
      const r=rows[f.bar], buy=f.kind==='BUY';
      svg('text',{x:Math.max(7,x(f.bar)),y:buy?y(r.low)+18:y(r.high)-7,
        'text-anchor':'middle',fill:buy?'#55dfb5':'#ff948b','font-size':14},buy?'▲':'▼');
    });
  }
  const fields=f=>[result.session.rows[f.bar-1].time, f.kind, f.side, decimal(f.price),
    f.reason, f.net===null?'':decimal(f.net)];
  function visibleFills(){
    return result.test.fills.slice(0,result.test.trace[Number($('frame').value)].fillCount);
  }
  function render(){
    if(!result) return;
    const {session,test,name,config}=result;
    const i=Number($('frame').value), current=test.trace[i], row=session.rows[i];
    const final=i===session.rows.length-1;
    $('result-title').textContent=name+' · '+session.name;
    $('net').textContent=sign(current.net); $('net').className=color(current.net);
    $('count').textContent=String(current.completed);
    $('cost').textContent=decimal(current.costs);
    $('dd').textContent=decimal(current.drawdown);
    $('comparison').hidden=baseline===null||!final;
    $('comparison').textContent=baseline===null?'':sign(current.net-baseline)+' credits vs previous run on this scenario (previous net '+sign(baseline)+')';
    $('clock').textContent=row.time+' IST';
    $('start').disabled=i===0; $('next').disabled=final; $('end').disabled=final;
    const action=final?'Session complete':i===session.rows.length-2?'Close at final open':'Rule · '+current.pending;
    $('state').textContent='Cash '+decimal(current.cash)+'  /  '+current.position+'  /  '+action+(current.note?'  /  '+current.note:'');
    $('caption').textContent=session.description+' Nifty index candles are marked at the close. Orders use the next open of the Nifty option. Fee '+config.fee.toFixed(2)+' and slippage '+config.slip.toFixed(2)+' per fill.';
    $('orders').replaceChildren();
    const visible=visibleFills();
    for(const f of visible){
      const tr=document.createElement('tr');
      fields(f).forEach((v,j)=>{
        const cell=create('td',v||'—');
        if(j===1)cell.className=f.kind==='BUY'?'up':'down';
        if(j===5 && f.net!==null)cell.className=color(f.net);
        tr.append(cell);
      });
      $('orders').append(tr);
    }
    if(!visible.length){
      const tr=create('tr',''),cell=create('td',final?'No trades matched these rules.':'No fills through this minute.');
      cell.colSpan=6;cell.style.textAlign='left';tr.append(cell);$('orders').append(tr);
    }
    $('csv').disabled=!visible.length;
    chart();
  }
  $('tabs').onclick=e=>{if(e.target.dataset.id && active!==e.target.dataset.id)pick(e.target.dataset.id)};
  $('reset').onclick=()=>pick(active,true);
  $('session').onchange=run;
  $('run').onclick=()=>{
    if(run() && window.innerWidth<=760)document.querySelector('.output').focus();
  };
  $('frame').oninput=render;
  $('start').onclick=()=>{$('frame').value=0;render()};
  $('end').onclick=()=>{$('frame').value=$('frame').max;render()};
  $('next').onclick=()=>{$('frame').stepUp();render()};
  $('example').onclick=()=>{$('rules').value=Paper.defaults[active];dirty()};
  for(const id of [...keys,'rules']) $(id).oninput=dirty;
  $('save').onclick=()=>{
    try{
      const {source,config}=checkedDraft();
      Paper.compile(source);
      const header=JSON.stringify({...config,scenario:$('session').value});
      download('vega-'+active+'.txt','text/plain','# VEGA/1 '+header+'\n'+source);
    }catch(e){$('message').textContent=e.message}
  };
  $('load').onclick=()=>$('file').click();
  $('file').onchange=async()=>{
    const file=$('file').files[0]; $('file').value='';
    if(!file)return;
    try{
      if(!/\.txt$/i.test(file.name)||file.size>13000)throw Error('Choose a small .txt rule file. Python files run separately.');
      let source=(await file.text()).replace(/\r\n?/g,'\n');
      let config=null;
      if(source.startsWith('# VEGA/1 ')){
        const lines=source.split('\n');
        config=JSON.parse(lines.shift().slice(9));
        source=lines.join('\n');
        if(!config||!['body','gap','delay','scenario'].every(k=>
          Array.from($(k==='scenario'?'session':k).options).some(o=>o.value===config[k]))
          || !['fee','slip'].every(k=>Number.isFinite(config[k])&&config[k]>=0&&config[k]<=10
            &&Math.round(config[k]*100)/100===config[k]))throw Error('Invalid saved settings.');
      }
      Paper.compile(source);
      if(active==='Python')pick('Custom');
      if(config){
        for(const key of keys) $(key).value=config[key];
        $('session').value=config.scenario;
      }
      $('rules').value=source;dirty();
    }catch(e){$('message').textContent=e.message}
  };
  $('csv').onclick=()=>download('vega-paper.csv','text/csv',
    ['time_ist,action,option,price,reason,net_credits',...visibleFills().map(f=>fields(f).join(','))].join('\r\n'));
  window.addEventListener('resize',chart);
  pick(hasPython?'Python':'S1');
})();
