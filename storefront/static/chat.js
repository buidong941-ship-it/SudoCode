/* SudoCode telesale: all product, cart and order facts come from the store API. */
(() => {
  'use strict';
  const root = document.getElementById('chat-root');
  if (!root || root.dataset.ready) return;
  root.dataset.ready = 'true';
  if(/^\/(checkout|orders|account)\/?$/.test(location.pathname))root.dataset.flow='form';
  const el = (tag, cls, txt) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (txt !== undefined) n.textContent = String(txt);
    return n;
  };
  const btn = (cls, txt, fn) => {
    const n = el('button', cls, txt); n.type = 'button'; n.addEventListener('click', fn); return n;
  };
  function glyph(){
    const ns='http://www.w3.org/2000/svg', svg=document.createElementNS(ns,'svg'), outline=document.createElementNS(ns,'path');
    svg.setAttribute('viewBox','0 0 24 24'); svg.setAttribute('width','19'); svg.setAttribute('height','19');
    svg.setAttribute('aria-hidden','true'); svg.setAttribute('fill','none'); svg.setAttribute('stroke','currentColor'); svg.setAttribute('stroke-width','1.6'); svg.setAttribute('stroke-linecap','round'); svg.setAttribute('stroke-linejoin','round');
    outline.setAttribute('d','M20 10.9a7.9 7.9 0 0 1-8 7.6 8.5 8.5 0 0 1-2.6-.4L5 19.5l.9-3.5A7.1 7.1 0 0 1 4 10.9a8 8 0 0 1 16 0ZM8.6 11h6.8');svg.append(outline);return svg;
  }
  const money = (v) => new Intl.NumberFormat('vi-VN', {style:'currency', currency:'VND'}).format(v);
  const launcher = el('button', 'st-chat-launch'); launcher.type='button';
  launcher.append(glyph(),el('span','st-launch-text','Tư vấn mua sắm'));
  launcher.setAttribute('aria-controls', 'st-chat-panel'); launcher.setAttribute('aria-expanded','false');
  launcher.setAttribute('aria-label','Mở trợ lý tư vấn mua sắm'); root.append(launcher);

  const box=el('section','st-chat-panel'); box.id='st-chat-panel'; box.hidden=true;
  box.setAttribute('role','dialog'); box.setAttribute('aria-labelledby','st-chat-title'); root.append(box);
  const head=el('div','st-chat-head');
  const titleBlock=el('div','st-chat-titles'); const title=el('h2','', 'Trợ lý mua sắm'); title.id='st-chat-title';
  titleBlock.append(title, el('span','st-chat-sub','Sudo Market'));
  const x = btn('st-chat-close','×', close); x.setAttribute('aria-label','Thu gọn hội thoại'); head.append(titleBlock,x); box.append(head);
  const list=el('div','st-chat-list'); list.setAttribute('role','log'); list.setAttribute('aria-label','Lịch sử hội thoại'); list.setAttribute('aria-live','polite'); list.setAttribute('aria-relevant','additions'); box.append(list);
  const note=el('div','st-chat-status',''); note.setAttribute('role','status'); box.append(note);
  const form=el('form','st-chat-form'); const input=el('textarea','st-chat-input'); input.rows=1; input.maxLength=900; input.placeholder='Hỏi về sản phẩm, so sánh hoặc tra đơn…'; input.setAttribute('aria-label','Nội dung câu hỏi');
  const send=el('button','st-chat-send','Gửi'); send.type='submit'; form.append(input,send); box.append(form);
  const footer=el('div','st-chat-foot','Giá và tồn kho được kiểm tra lại khi đặt hàng.'); box.append(footer);
  let backFocus, busy=false, principal=null, requestId=0, failedMessage=null;
  function welcome() {
    list.replaceChildren(); failedMessage=null;
    const hero=el('div','st-chat-intro'); hero.append(el('h3','','Bạn cần tìm sản phẩm gì?'),el('p','','Bạn có thể hỏi theo ngân sách, so sánh hai mẫu hoặc kiểm tra đơn hàng.'));
    const prompts=el('div','st-chat-presets');
    const presets=[['Chọn máy lọc cho phòng 25 m²','Phòng 25 m² có trẻ nhỏ, tầm 6 triệu thì chọn máy lọc nào?'],['So sánh AirPure X và Y','So sánh AirPure X và AirPure Y'],['Theo dõi đơn hàng','Đơn của tôi đang ở đâu?'],['Nhờ nhân viên hỗ trợ','Mình muốn gặp nhân viên'],['Yêu cầu đã gửi','Kiểm tra yêu cầu hỗ trợ của tôi']];
    for(const [label,q] of presets){const suggestion=btn('st-chat-chip',label,()=>ask(q));const arrow=el('span','','›');arrow.setAttribute('aria-hidden','true');suggestion.append(arrow);prompts.append(suggestion);}
    hero.append(prompts); list.append(hero); note.textContent='';
  }
  function syncUser(u) {
    const id=String(u?.id ?? u?.user_id ?? 'guest');
    if(principal!==null && id!==principal) { requestId++; busy=false; input.disabled=false; send.disabled=false; welcome(); }
    principal=id;
  }
  const compact=window.matchMedia('(max-width: 680px)');
  const storeSurfaces=[...document.querySelectorAll('body > header, body > main, body > footer')];
  function syncModal(){
    const isModal=compact.matches&&!box.hidden;
    if(isModal)box.setAttribute('aria-modal','true');else box.removeAttribute('aria-modal');
    storeSurfaces.forEach(n=>{n.inert=isModal});
  }
  compact.addEventListener('change',syncModal);
  function open(q) {
    if(box.hidden) backFocus=document.activeElement;
    box.hidden=false; launcher.hidden=true; launcher.setAttribute('aria-expanded','true'); document.body.classList.add('st-chat-open'); syncModal();
    if (typeof q==='string' && q.trim()) ask(q.trim()); else input.focus({preventScroll:true});
  }
  function close() {
    box.hidden=true; launcher.hidden=false; launcher.setAttribute('aria-expanded','false'); document.body.classList.remove('st-chat-open'); syncModal();
    if (backFocus?.isConnected && backFocus!==document.body) backFocus.focus({preventScroll:true}); else launcher.focus({preventScroll:true});
  }
  function bubble(text, mine) {
    const row=el('div',mine?'st-chat-row st-chat-mine':'st-chat-row'); row.append(el('span','st-chat-speaker',mine?'Bạn':'Tư vấn mua sắm'),el('div','st-chat-bubble',text));
    list.append(row); list.scrollTop=list.scrollHeight; return row;
  }
  function href(path) {
    try { const u=new URL(path,location.origin); return u.origin===location.origin && ['http:','https:'].includes(u.protocol) ? u.pathname+u.search+u.hash : null; } catch (_) { return null; }
  }
  function renderCard(c) {
    const card=el('article','st-product-card'); const target=href(c.url)||'/products/'+encodeURIComponent(c.sku);
    const pic=el('a','st-prod-image'); pic.href=target; pic.setAttribute('aria-label','Xem '+c.title);
    const media=window.SudoShop?.mediaFor?.({sku:c.sku, name:c.title, category:c.category,image_url:c.image_url});
    const img=el('img'); const src=media?.url || c.image_url || '/static/media/accessory.svg'; img.loading='lazy';
    const illustration=Boolean(c.illustration||media?.illustration||!c.image_url); img.alt=illustration?'Minh họa nhóm sản phẩm':'Ảnh '+c.title;
    // Only shop-owned media, or HTTPS product media approved by the catalog pipeline.
    try {const u=new URL(src,location.origin); img.src=(u.origin===location.origin || u.protocol==='https:')?u.href:'/static/media/accessory.svg';} catch {img.src='/static/media/accessory.svg';}
    img.addEventListener('error',()=>{ if(!img.src.endsWith('/static/media/accessory.svg')) { img.src='/static/media/accessory.svg'; img.alt='Minh họa nhóm sản phẩm'; if(!pic.querySelector('.st-media-credit'))pic.append(el('span','st-media-credit','Minh họa')); } },{once:true});
    pic.append(img); if(illustration) pic.append(el('span','st-media-credit','Minh họa'));
    const inf=el('div','st-prod-info'), title=el('a','st-prod-title',c.title); title.href=target;
    const stock=el('span','st-prod-stock'+(Number(c.stock)>0?'':' st-stock-out'), Number(c.stock)>0?'Còn hàng':'Hết hàng'); inf.append(title,el('strong','st-prod-price',money(c.price)),stock);
    card.append(pic,inf); if(c.reason) card.append(el('p','st-prod-reason',c.reason));
    const acts=el('div','st-prod-acts'); const detail=el('a','st-chat-action',c.has_variants?'Chọn phiên bản':'Chi tiết'); detail.href=target; acts.append(detail);
    const cmp=btn('st-chat-action','So sánh',()=>{
      if(typeof window.SudoShop?.toggleCompare==='function'){ window.SudoShop.toggleCompare(c.sku); close(); }
      else location.assign('/?compare='+encodeURIComponent(c.sku));
    }); acts.append(cmp);
    if(!c.has_variants && Number(c.stock)>0) {
      const add=btn('st-chat-add','Thêm vào giỏ',async()=>{
        if(add.disabled)return; add.disabled=true; add.textContent='Đang thêm…';
        try {
          if (!window.SudoShop?.addToCart) throw new Error('Mở trang sản phẩm để thêm vào giỏ.');
          await window.SudoShop.addToCart(c.sku,1);
          add.textContent='Đã thêm ✓';
          const cart=el('a','st-chat-action','Xem giỏ'); cart.href='/cart'; acts.append(cart);
          note.textContent='Đã thêm một sản phẩm vào giỏ chung.';
        } catch(e) { add.disabled=false; add.textContent='Thêm vào giỏ'; note.textContent=e.message||'Không thể thêm vào giỏ.'; }
      }); acts.append(add);
    }
    card.append(acts);return card;
  }
  function supportForm(kind) {
    const f=el('form','st-support-form'), callback=kind==='callback';
    f.append(el('strong','',callback?'Yêu cầu nhân viên gọi lại':'Yêu cầu nhân viên hỗ trợ'));
    f.append(el('p','','Chỉ các thông tin nhập dưới đây được ghi vào hàng đợi. Nội dung hội thoại không được đính kèm.'));
    function field(label, n) { const l=el('label','',label);l.append(n);f.append(l);return n; }
    let phone, time;
    if(callback){
      phone=field('Số điện thoại để liên hệ',el('input'));phone.type='tel';phone.required=true;phone.autocomplete='tel';phone.placeholder='0… hoặc +84…';phone.maxLength=25;
      time=field('Giờ mong muốn (Việt Nam, không bắt buộc)',el('input'));time.type='datetime-local';
    }
    const topic=field('Lời nhắn riêng cho nhân viên (không bắt buộc)',el('textarea'));topic.rows=2; topic.maxLength=250;
    const confirm=el('button','st-chat-add','Xác nhận gửi yêu cầu');confirm.type='submit';f.append(confirm);
    const help=el('p','');help.setAttribute('role','status');f.append(help);
    const key=Array.from(crypto.getRandomValues(new Uint8Array(12)),b=>b.toString(16).padStart(2,'0')).join('');
    f.addEventListener('submit',async e=>{
      e.preventDefault(); if(confirm.disabled||!f.reportValidity())return;
      confirm.disabled=true; help.textContent='Đang ghi nhận…';
      try {
        const sr=await fetch('/api/session',{credentials:'same-origin',cache:'no-store'}); if(!sr.ok)throw new Error('Không đọc được phiên đăng nhập.');
        const ss=await sr.json();if(!ss.user||String(ss.user.id)!==principal)throw new Error('Phiên đăng nhập đã thay đổi. Hãy mở lại trợ lý.');
        const payload={kind,confirmed:true,idempotency_key:key,topic:topic.value};
        if(callback){payload.phone=phone.value;payload.preferred_at=time.value?time.value+':00+07:00':'';}
        const res=await fetch('/api/chat/requests',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':ss.csrf_token},body:JSON.stringify(payload)});
        const record=await res.json(); if(!res.ok)throw new Error(record.message||'Không thể gửi yêu cầu.');
        f.replaceChildren(el('strong','','Đã ghi nhận '+record.id),el('p','','Yêu cầu đang chờ nhân viên tiếp nhận. Chưa có cuộc gọi nào được thực hiện.'));
      }catch(err){confirm.disabled=false;help.textContent=err.message||'Chưa thể xác nhận kết quả. Bạn có thể kiểm tra Yêu cầu đã gửi.';}
    });
    return f;
  }
  async function ask(message) {
    if(busy || !message?.trim())return;
    busy=true; send.disabled=true; const id=++requestId; input.value='';
    const outgoing=failedMessage?.text===message && failedMessage.row.isConnected?failedMessage.row:bubble(message,true);
    outgoing.querySelector('.st-chat-failed')?.remove(); failedMessage=null; note.textContent='Đang kiểm tra…';
    try {
      const sr=await fetch('/api/session',{credentials:'same-origin',cache:'no-store'}); if(!sr.ok)throw new Error('Chưa đọc được phiên mua sắm. Vui lòng thử lại.');
      const s=await sr.json(); syncUser(s.user); if(id!==requestId)return;
      const match=location.pathname.match(/^\/products\/([^/]+)\/?$/);
      const res=await fetch('/api/chat',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':s.csrf_token||''},body:JSON.stringify({text:message,context:match?{sku:decodeURIComponent(match[1])}:{}})});
      const data=await res.json(); if(id!==requestId)return; if(!res.ok)throw new Error(data.message||'Trợ lý chưa trả lời được.');
      const row=bubble(data.reply||data.text,false);
      if(Array.isArray(data.cards)&&data.cards.length){
        const cards=el('div','st-chat-cards');data.cards.forEach(c=>cards.append(renderCard(c))); row.append(cards);
      }
      if(Array.isArray(data.actions)){
        const acts=el('div','st-chat-links'); data.actions.forEach(a=>{const dest=href(a.url);if(dest){const button=el('a','st-chat-action',a.label);button.href=dest;acts.append(button);}}); if(acts.childNodes.length)row.append(acts);
      }
      if(data.form?.type==='support_request' && ['callback','handoff'].includes(data.form.kind)) row.append(supportForm(data.form.kind));
      if(Array.isArray(data.tools)){
        const labels={'catalog.search':'catalog','inventory.check':'tồn kho','pricing.get_quote':'báo giá','order.status':'đơn hàng','cart.read':'giỏ hàng','policy.lookup':'chính sách','support.status':'yêu cầu hỗ trợ'};
        const sources=[...new Set(data.tools)].filter(k=>Object.hasOwn(labels,k)).map(k=>labels[k]);
        if(sources.length)row.append(el('p','st-chat-tools','Đối chiếu: '+sources.join(', ')+'.'));
      }
      if(data.mode==='catalog') row.append(el('small','st-chat-mode','Chế độ theo quy tắc'));
      else if(['qwen','deepseek'].includes(data.mode))row.append(el('small','st-chat-mode','AI · '+data.mode));
      note.textContent=''; list.scrollTop=list.scrollHeight;
    } catch(e) { if(id!==requestId)return; outgoing.append(el('small','st-chat-failed','Chưa có phản hồi')); failedMessage={text:message,row:outgoing}; note.textContent=e.message||'Chưa nhận được phản hồi. Vui lòng thử lại.'; input.value=message; }
    finally { if(id===requestId){busy=false;send.disabled=false;if(!box.hidden)input.focus({preventScroll:true});} }
  }
  form.addEventListener('submit',e=>{e.preventDefault();ask(input.value)});
  input.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();ask(input.value)}});
  box.addEventListener('keydown',e=>{
    if(e.key==='Escape'){e.preventDefault();close();return;}
    if(e.key==='Tab'&&compact.matches) {
      const focusables=Array.from(box.querySelectorAll('button:not(:disabled),a[href],textarea:not(:disabled),input:not(:disabled)')).filter(n=>n.offsetParent!==null);
      const first=focusables[0],last=focusables.at(-1);
      if(e.shiftKey&&document.activeElement===first){e.preventDefault();last?.focus();}
      else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}
    }
  });
  launcher.addEventListener('click',()=>open());
  document.addEventListener('click',e=>{const trigger=e.target.closest?.('[data-open-chat]'); if(trigger){e.preventDefault();open(trigger.dataset.question||undefined);}});
  window.addEventListener('sudoshop:session',evt=>{const d=evt.detail;if(d&&Object.prototype.hasOwnProperty.call(d,'user'))syncUser(d.user);});
  window.SudoChat={open,close}; welcome();
})();
