// Run with node --test test_paper.js. No packages or network required.
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {defaults,settings,run,compile}=require('./paper_engine.js');
const html=fs.readFileSync(path.join(__dirname,'demo','paper.html'),'utf8');
const data=JSON.parse(html.split('<script id="paper-data" type="application/json">')[1].split('</script>')[0]);
const [trend, failed, sideways]=data.sessions;

test('S1 prices the call at the next open and accounts for both sides',()=>{
  const t=run(trend,defaults.S1);
  assert.equal(t.trace[21].pending,'CALL');
  assert.equal(t.trace[21].fillCount,0);
  assert.equal(t.trace[22].position,'CALL');
  assert.equal(t.trace[35].pending,'EXIT');
  assert.equal(t.trace[36].position,'Flat');
  assert.deepEqual(t.fills.map(f=>[f.bar,f.kind,f.price]),[[22,'BUY',8937],[36,'SELL',10226]]);
  assert.equal(t.trace.at(-1).costs,30);
  assert.equal(t.trace.at(-1).net,1269);
  assert.equal(run(trend,defaults.S1,{...settings,slip:0,fee:0}).trace.at(-1).net,1299);
});
test('settings change strategy decisions',()=>{
  assert.equal(run(trend,defaults.S1,{...settings,body:'1.2'}).fills.length,0);
  assert.ok(run(sideways,defaults.S1,{...settings,body:'0.25'}).fills.length);
  assert.ok(run(sideways,defaults.S2).fills.length);
  assert.equal(run(sideways,defaults.S2,{...settings,gap:'4',delay:'0'}).fills.length,0);
});
test('switching sides always sells first, then uses the correct option',()=>{
  const t=run(trend,'CALL if flat\nPUT if in_call');
  assert.deepEqual(t.fills.map(f=>f.kind),['BUY','SELL','BUY','SELL']);
  assert.equal(t.fills[1].bar,t.fills[2].bar);
  assert.equal(t.fills[2].side,'PUT');
  assert.equal(t.fills[2].price,Math.round(trend.rows[2].put_open*100)+5);
  assert.equal(t.fills[3].reason,'Session end');
});
test('repeated buys never stack and the final open forces an exit',()=>{
  const t=run(failed,'CALL if close > 0');
  assert.equal(t.trades.length,1);
  assert.equal(t.fills.at(-1).bar,failed.rows.length-1);
  assert.equal(t.trace.at(-1).position,'Flat');
  assert.ok(t.trace.at(-1).drawdown>0);
  assert.equal(t.trace.at(-1).cash-t.start,t.trades[0].net);
});
test('a late signal cannot open on the final bar',()=>{
  const tiny={...trend,rows:trend.rows.slice(0,3)};
  assert.equal(run(tiny,'CALL if close < 517').fills.length,0);
});
test('first matching rule wins, AND binds first, unmatched rules wait',()=>{
  const check=compile('# hello\nEXIT if held >= 5 or in_put and close > 8\nCALL if flat');
  assert.equal(check({held:6,flat:true}),'EXIT');
  assert.equal(check({held:0,flat:true,close:10}),'CALL');
  assert.equal(check({held:0,in_put:true,close:7}),'WAIT');
});
test('errors are explicit and no free-form script runs',()=>{
  for(const src of ['','return 0','EXIT if constructor','PUT if close > tomorrow',
    'CALL if alert(1)','EXIT if in_put || true','x'.repeat(3001)]){
    assert.throws(()=>compile(src));
  }
  assert.throws(()=>run(trend,defaults.S1,{...settings,fee:NaN}));
  assert.throws(()=>run(trend,defaults.S1,{...settings,slip:-1}));
});
test('python signals use the same ledger',()=>{
  const python={...trend,custom:trend.s1['0.4']};
  assert.deepEqual(run(python,'',settings,true),run(trend,defaults.S1));
});
test('an unaffordable entry leaves the account flat',()=>{
  const copy=structuredClone(trend);
  copy.rows[22].call_open=1000;
  const t=run(copy,defaults.S1);
  assert.equal(t.fills.length,0);
  assert.equal(t.trace[22].note,'Insufficient virtual cash');
});
test('for every parameter combination cash, costs and trades reconcile',()=>{
  for(const session of data.sessions){
    for(const key of Object.keys(session.s2)){
      const [gap,delay]=key.split('/');
      for(const body of Object.keys(session.s1)){
        for(const src of Object.values(defaults)){
          const t=run(session,src,{...settings,body,gap,delay});
          const last=t.trace.at(-1);
          assert.equal(last.position,'Flat');
          assert.equal(last.net,t.trades.reduce((sum,x)=>sum+x.net,0));
          assert.equal(last.costs,t.fills.length*15);
          assert.equal(last.completed*2,t.fills.length);
        }
      }
    }
  }
});
