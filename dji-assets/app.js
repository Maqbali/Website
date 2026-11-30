(() => {
  'use strict';
  const grid = document.getElementById('device-grid');
  const status = document.getElementById('dji-status');
  const success = document.getElementById('dji-last-success');
  const attempt = document.getElementById('dji-last-attempt');
  const interval = 6 * 60 * 60 * 1000;
  const dataURL = '/dji-assets/firmware.json';
  let lastData = null;
  const labels = {pending:'بانتظار أول تحقق آلي',ok:'تم التحقق بنجاح',updated:'تم اكتشاف تحديث جديد',error:'تعذر التحقق — آخر بيانات موثوقة',stale:'تأخر التحقق — آخر بيانات موثوقة'};
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const append = (parent, ...children) => {parent.append(...children); return parent;};
  const timestamp = (value) => {
    if (!value) return NaN;
    return Date.parse(value);
  };
  const formatter = new Intl.DateTimeFormat('ar-OM', {timeZone:'Asia/Muscat',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  const setTime = (node, value) => {
    if (Number.isFinite(timestamp(value))) {
      node.dateTime=value;
      node.textContent=formatter.format(new Date(value))+' (عُمان)';
    } else {
      node.removeAttribute('datetime');
      node.textContent='—';
    }
  };
  function officialLink(value) {
    try {
      const u=new URL(value);
      const host=u.hostname.toLowerCase();
      return u.protocol==='https:' && !u.username && !u.password && (!u.port || u.port==='443') && (host==='dji.com'||host.endsWith('.dji.com')||host==='djicdn.com'||host.endsWith('.djicdn.com')) ? u.href : null;
    } catch {return null;}
  }
  const versionKey = (v) => {
    if (typeof v !== 'string' || !/^v?\d{1,3}\.\d{1,3}\.\d{1,6}$/i.test(v)) throw new Error('Invalid version');
    return v.replace(/^v/i,'').split('.').map(Number);
  };
  function compare(a,b) {
    const x=versionKey(a.version),y=versionKey(b.version);
    for (let i=0;i<x.length;i++) if(x[i]!==y[i]) return y[i]-x[i];
    return b.date.localeCompare(a.date);
  }
  function validate(data) {
    if (data?.schema_version!==1 || !Array.isArray(data.devices)||!data.devices.length) throw new Error('Invalid data');
    for (const device of data.devices) {
      if (!device || typeof device.id!=='string'|| typeof device.name!=='string'||typeof device.category!=='string'||!Array.isArray(device.releases)||!labels[device.status]||!officialLink(device.official_url)) throw new Error('Invalid device');
      const versions=new Set();
      for (const r of device.releases) {
        const k=versionKey(r.version).join('.');
        if (versions.has(k) || !/^\d{4}-\d{2}-\d{2}$/.test(r.date)||!Number.isFinite(Date.parse(r.date))||!Array.isArray(r.notes_ar)||!Array.isArray(r.notes_untranslated)||![...r.notes_ar,...r.notes_untranslated].every(n=>typeof n==='string')||!officialLink(r.source_url)) throw new Error('Invalid release');
        versions.add(k);
      }
      device.releases.sort(compare);
    }
    return data;
  }
  function state(device) {
    if(device.status==='error') return 'error';
    if(device.status==='pending'||!Number.isFinite(timestamp(device.last_success_at))) return 'pending';
    // A late scheduled run must not be represented as an active connection.
    if(Date.now()-timestamp(device.last_success_at)>interval+60*60*1000) return 'stale';
    return device.status;
  }
  function icon() {
    const ns='http://www.w3.org/2000/svg';
    const s=document.createElementNS(ns,'svg');
    s.setAttribute('viewBox','0 0 24 24'); s.setAttribute('fill','none'); s.setAttribute('aria-hidden','true');
    const shapes=[['path',{d:'M2 7h4M18 7h4M2 17h4M18 17h4M7 2v4M18 7h4M18 17h4M17 2v4M7 18v4M17 18v4','stroke-linecap':'round'}],['rect',{x:'7',y:'7',width:'10',height:'10',rx:'2'}],['circle',{cx:'12',cy:'12',r:'2'}]];
    for (const [tag,attrs] of shapes) {
      const p=document.createElementNS(ns,tag);
      for(const [k,v] of Object.entries(attrs)) p.setAttribute(k,v);
      p.setAttribute('stroke','currentColor'); p.setAttribute('stroke-width','1.5'); s.append(p);
    }
    return append(el('div','device-icon'),s);
  }
  function releaseNotes(release) {
    const wrap=el('div','dji-details');
    wrap.append(el('h3','','تفاصيل التحديث'));
    if(release.notes_ar.length) wrap.append(append(el('ul',''),...release.notes_ar.map(n=>el('li','',n))));
    if(release.notes_untranslated.length) {
      wrap.append(el('p','dji-original-label','نص المصدر الرسمي — لم تتوفر ترجمته العربية بعد:'));
      const list=append(el('ul',''),...release.notes_untranslated.map(n=>el('li','',n)));
      list.lang='en'; list.dir='ltr'; wrap.append(list);
    }
    if(!release.notes_ar.length&&!release.notes_untranslated.length) wrap.append(el('p','','لم تُنشر تفاصيل متاحة.'));
    return wrap;
  }
  function renderDevice(d, open) {
    const card=el('article','device-card'); card.dataset.device=d.id;
    const head=append(el('div','device-header'),icon(),append(el('div','device-title'),el('h2','device-name',d.name),el('p','device-category',d.category)));
    card.append(head);
    const latest=d.releases[0];
    if(!latest) {card.append(el('p','dji-notice','لا تتوفر بيانات موثوقة حتى الآن.'));return card;}
    const s=state(d);
    const badge=el('span','badge '+(s==='updated'?'update':'latest'),s==='updated'?'جديد':'آخر إصدار موثّق');
    head.append(badge);
    const version=el('bdi','dji-latest-version',latest.version);
    card.append(append(el('div','dji-latest'),append(el('div',''),el('p','dji-latest-label','أحدث إصدار موثّق'),version)));
    const date=el('time','fw-version',latest.date);date.dateTime=latest.date;
    card.append(append(el('div','dji-meta'),el('span','dji-date','تاريخ الإصدار'),date));
    if(s==='error'||s==='stale'||s==='pending') card.append(el('p','dji-original-label',labels[s]));
    card.append(releaseNotes(latest));
    if(d.releases.length>1) {
      const history=el('details','dji-history');history.open=open;
      history.append(el('summary','','سجل الإصدارات السابقة ('+(d.releases.length-1)+')'));
      for(const r of d.releases.slice(1)) {
        const date=el('time','fw-date',r.date); date.dateTime=r.date;
        history.append(append(el('div','firmware-row'),append(el('div','fw-info'),el('span','fw-version old',r.version)),date));
      }
      card.append(history);
    }
    const link=el('a','download-btn','عرض المصدر الرسمي');
    link.href=officialLink(d.official_url);link.target='_blank';link.rel='noopener noreferrer';
    card.append(link);
    return card;
  }
  function render(data) {
    const oldOpen=new Map([...grid.querySelectorAll('[data-device]')].map(c=>[c.dataset.device,!!c.querySelector('details[open]')]));
    const devices=data.devices;
    const states=devices.map(state);
    const global=states.includes('error')?'error':states.includes('stale')?'stale':states.includes('pending')?'pending':states.includes('updated')?'updated':'ok';
    status.dataset.state=global;
    status.textContent=labels[global];
    // The earliest verified time is the most conservative for multiple devices.
    const timeValues=(key)=>devices.map(d=>d[key]).filter(v=>Number.isFinite(timestamp(v))).sort((a,b)=>timestamp(a)-timestamp(b));
    const successes=timeValues('last_success_at');const attempts=timeValues('last_attempt_at');
    setTime(success,successes.length===devices.length?successes[0]:null);
    setTime(attempt,attempts.at(-1)||null);
    grid.replaceChildren(...devices.map(d=>renderDevice(d,oldOpen.get(d.id)||false)));
  }
  let loading=false;
  async function load() {
    if(loading)return;
    loading=true;
    try {
      const response=await fetch(dataURL,{cache:'no-store',credentials:'same-origin'});
      if(!response.ok)throw new Error('HTTP '+response.status);
      const data=validate(await response.json());
      lastData=data;render(data);
    } catch(error) {
      console.warn('DJI data unavailable:',error);
      if(lastData)render(lastData);
      else grid.replaceChildren(el('p','dji-notice','تعذر قراءة معلومات الإصدارات. يرجى إعادة المحاولة لاحقًا.'));
      status.dataset.state='error';status.textContent='تعذر قراءة بيانات الموقع';
    } finally {loading=false;}
  }
  load();
  // Read updated JSON on returning to the page; the server checks DJI independently.
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)load();});
  window.addEventListener('pageshow',event=>{if(event.persisted)load();});
  setInterval(load,interval);
})();
