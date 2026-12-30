'use strict';
// Plain-text rules only. No JavaScript evaluation, external imports or account access.
const Paper = (() => {
  const defaults = {
    S1: 'EXIT if s1_exit\nCALL if s1_entry',
    S2: 'CALL if s2_call\nPUT if s2_put',
    Custom: '# Follow the short average. Leave after eight bars.\nEXIT if held >= 8\nCALL if ema9 > ema20 and close > previous\nPUT if ema9 < ema20 and close < previous'
  };
  const settings = {body:'0.4', gap:'1', delay:'3', fee:0.10, slip:0.05};
  const flags = new Set(['s1_entry','s1_exit','s2_call','s2_put','in_call','in_put','flat']);
  const numbers = new Set(['open','high','low','close','previous','ema9','ema20','ema200',
    'sensex','call','put','sensex_call','sensex_put','held','entry','premium','change']);
  const compare = {
    '>': (a,b) => a>b, '<': (a,b) => a<b, '>=': (a,b) => a>=b,
    '<=': (a,b) => a<=b, '==': (a,b) => a===b, '!=': (a,b) => a!==b
  };
  function number(term) {
    if (numbers.has(term)) return ctx => ctx[term];
    if (/^-?(?:\d+\.?\d*|\.\d+)$/.test(term) && Number.isFinite(Number(term))) {
      const value = Number(term);
      return () => value;
    }
    throw Error('Unknown number or field “'+term+'”. Check the field list.');
  }
  function clause(part) {
    if (flags.has(part)) return ctx => ctx[part];
    const match = /^(\S+?)\s*(>=|<=|==|!=|>|<)\s*(\S+)$/.exec(part);
    if (!match) throw Error('Use a flag or comparison such as close > ema9.');
    const left = number(match[1]), right = number(match[3]), op = compare[match[2]];
    return ctx => op(left(ctx),right(ctx));
  }
  function compile(source) {
    if (typeof source !== 'string' || source.length > 3000) throw Error('Rules must fit in 3,000 characters.');
    const rules = [];
    source.split('\n').forEach((line,index) => {
      const text = line.split('#')[0].trim().toLowerCase();
      if (!text) return;
      try {
        const match = /^(call|put|exit|wait)\s+if\s+(.+)$/.exec(text);
        if (!match) throw Error('Start with CALL, PUT, EXIT or WAIT followed by if and a condition.');
        const groups = match[2].split(/\s+or\s+/).map(gr => gr.split(/\s+and\s+/).map(clause));
        rules.push({action:match[1].toUpperCase(), groups});
      } catch (error) {
        throw Error('Line '+(index+1)+' · '+error.message);
      }
    });
    if (!rules.length) throw Error('Add at least one rule.');
    return ctx => {
      for (const rule of rules) {
        if (rule.groups.some(g => g.every(fn => fn(ctx)))) return rule.action;
      }
      return 'WAIT';
    };
  }
  function cents(n) {
    if (!Number.isFinite(n) || n<0 || n>1000000) throw Error('Invalid simulated price.');
    return Math.round(n*100);
  }
  function run(session, source, options=settings, python=false) {
    const rows = session.rows, s1 = session.s1[options.body], s2 = session.s2[options.gap+'/'+options.delay];
    if (!s1 || !s2 || rows.length<3 || (python && !session.custom)) throw Error('This configuration is unavailable.');
    const decide = python ? null : compile(source);
    const fee = cents(options.fee), slip = cents(options.slip);
    if (fee>1000 || slip>1000) throw Error('Choose costs from 0 to 10 credits per side.');
    // All accounting uses hundredths of a credit. One long option at a time.
    const start = 100000, fills = [], trades = [], trace = [];
    let cash=start, peak=start, drawdown=0, costs=0, position=null, pending='WAIT';
    for (let i=0; i<rows.length; i++) {
      const r=rows[i], last=i===rows.length-1;
      const target = last ? 'EXIT' : pending;
      const reason = last ? 'Session end' : target === 'EXIT' ? 'Exit rule' : 'Switch';
      // A close at i-1 can only affect the open at i. Close before changing sides.
      if (position && target!=='WAIT' && target!==position.side) {
        const price = cents(r[position.side.toLowerCase()+'_open']) - slip;
        if (price<=0) throw Error('No valid sale price. Lower slippage.');
        cash += price-fee;
        costs += slip+fee;
        const net = price-position.price-2*fee;
        fills.push({bar:i, side:position.side, price, kind:'SELL', reason, net});
        trades.push({...position, exit:i, sale:price, net, reason});
        position=null;
      }
      let note='';
      if (!position && ['CALL','PUT'].includes(target)) {
        const price = cents(r[target.toLowerCase()+'_open']) + slip;
        if (price<=slip) throw Error('No valid purchase price.');
        if (price+fee<=cash) {
          cash -= price+fee;
          costs += slip+fee;
          position={side:target, bar:i, price};
          fills.push({bar:i, side:target, price, kind:'BUY', reason:'Entry', net:null});
        } else note='Insufficient virtual cash';
      }
      const premium = position ? r[position.side.toLowerCase()] : 0;
      const equity = cash + (position ? cents(premium) : 0);
      peak = Math.max(peak,equity);
      drawdown = Math.max(drawdown,peak-equity);
      const context = {...r, s1_entry:s1[i]==='CALL', s1_exit:s1[i]==='EXIT',
        s2_call:s2[i]==='CALL', s2_put:s2[i]==='PUT',
        in_call:position?.side==='CALL', in_put:position?.side==='PUT', flat:!position,
        entry:position ? position.price/100 : 0, held:position ? i-position.bar+1 : 0,
        premium, change:Math.round((r.close-r.previous)*100)/100};
      pending = i>=rows.length-2 ? 'WAIT' : python ? session.custom[i] : decide(context);
      if (!['WAIT','CALL','PUT','EXIT'].includes(pending)) throw Error('Unknown strategy action.');
      trace.push({cash, equity, drawdown, costs, net:equity-start, position:position?.side || 'Flat',
        pending, note, completed:trades.length, fillCount:fills.length});
    }
    return {start, fills, trades, trace};
  }
  return {defaults, settings, compile, run};
})();
if (typeof module !== 'undefined' && module.exports) module.exports=Paper;
