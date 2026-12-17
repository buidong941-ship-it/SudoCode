/* SudoCode store operations. The server, never these UI checks, authorizes every operation. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const model = { user:null, role:'guest', csrf:'', tab:'orders', rows:[], text:'', filter:'', seq:0, mutation:false };
  const page = {
    orders:{label:'Đơn hàng',icon:'bag',title:'Hàng đợi đơn hàng',desc:'Tiếp nhận đơn mới, kiểm tra chi tiết và cập nhật từng bước giao hàng.',list:'Danh sách đơn',kicker:'Xử lý đơn',endpoint:'/api/staff/orders',find:'Tìm mã đơn hoặc người nhận…'},
    contacts:{label:'Liên hệ từ AI',icon:'contact',title:'Tiếp nhận từ AI',desc:'Xử lý yêu cầu gọi lại hoặc chuyển tư vấn viên mà khách đã xác nhận trong chat.',list:'Yêu cầu liên hệ',kicker:'CSKH',endpoint:'/api/staff/chat-requests',find:'Tìm mã hoặc loại yêu cầu…'},
    products:{label:'Sản phẩm',icon:'box',title:'Danh mục sản phẩm',desc:'Quản lý giá bán, số lượng tồn và trạng thái hiển thị trong cửa hàng.',list:'Sản phẩm trong hệ thống',kicker:'Danh mục',endpoint:'/api/admin/products',find:'Tìm tên, SKU hoặc danh mục…'},
    promotions:{label:'Khuyến mãi',icon:'tag',title:'Khuyến mãi cửa hàng',desc:'Bật hoặc tắt mã trong cửa hàng. Điều kiện và thời gian áp dụng vẫn theo quy định BTC.',list:'Chương trình khuyến mãi',kicker:'Ưu đãi',endpoint:'/api/admin/promotions',find:'Tìm tên hoặc mã khuyến mãi…'},
    users:{label:'Tài khoản',icon:'users',title:'Quyền tài khoản',desc:'Chỉ cấp vai trò phù hợp với trách nhiệm. Thay đổi được lưu trong nhật ký.',list:'Người dùng',kicker:'Phân quyền',endpoint:'/api/admin/users',find:'Tìm tên hoặc email…'},
    audit:{label:'Nhật ký',icon:'audit',title:'Nhật ký vận hành',desc:'Đối chiếu người thực hiện, đối tượng và thời điểm thay đổi.',list:'Hoạt động đã ghi nhận',kicker:'Truy vết',endpoint:'/api/admin/audit',find:'Tìm hành động, người thực hiện…'}
  };
  const statusLabels={pending:'Chờ xác nhận',confirmed:'Đã xác nhận',shipping:'Đang giao',delivered:'Đã giao',cancelled:'Đã hủy'};
  const contactsStatus={open:'Chờ tiếp nhận',assigned:'Đang xử lý',resolved:'Đã xử lý'},contactKinds={callback:'Hẹn gọi lại',handoff:'Gặp tư vấn viên'};
  const roles={guest:'Khách vãng lai',customer:'Khách mua',staff:'Nhân viên',admin:'Quản trị'};
  const actions={confirmed:'Xác nhận đơn',shipping:'Chuyển sang đang giao',delivered:'Xác nhận đã giao',cancelled:'Hủy đơn'};
  const nextStates={pending:['confirmed','cancelled'],confirmed:['shipping','cancelled'],shipping:['delivered']};
  const fmtMoney=new Intl.NumberFormat('vi-VN',{style:'currency',currency:'VND'}), fmtNumber=new Intl.NumberFormat('vi-VN');
  const fmtTime=new Intl.DateTimeFormat('vi-VN',{dateStyle:'short',timeStyle:'short',timeZone:'Asia/Ho_Chi_Minh'});
  const money=v=>v==null||v===''||!Number.isFinite(Number(v))?'—':fmtMoney.format(Number(v));
  const num=v=>v==null||v===''||!Number.isFinite(Number(v))?'—':fmtNumber.format(Number(v));
  const time=v=>{if(!v)return '—';const d=new Date(v);return Number.isNaN(d.getTime())?String(v):fmtTime.format(d)};
  const idOf=o=>String(o.order_id??o.id??''), sLabel=k=>statusLabels[k]||k||'Chưa rõ';
  const clean=s=>String(s??'').toLocaleLowerCase('vi').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/đ/g,'d');
  function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=String(text);return n}
  function add(n,...children){for(const c of children)if(c!=null)n.append(c);return n}
  function icon(id){const n=document.createElementNS('http://www.w3.org/2000/svg','svg');n.setAttribute('aria-hidden','true');const u=document.createElementNS(n.namespaceURI,'use');u.setAttribute('href','#i-'+id);n.append(u);return n}
  function btn(label,fn,cls='btn ghost small'){const b=el('button',cls,label);b.type='button';b.addEventListener('click',fn);return b}
  function anchor(label,url,cls='btn'){const a=el('a',cls,label);a.href=url;return a}
  function badge(label,color=''){return el('span','badge '+color,label)}
  function block(primary,sub){return add(el('div'),el('div','cell-main',primary??'—'),sub?el('div','cell-sub',sub):null)}
  function linkTxt(text){return String(text??'').trim()||'—'}
  function safeArray(v){return Array.isArray(v)?v:[]}
  const detailText=(v)=>{if(v==null)return '—';if(typeof v==='object')return Object.entries(v).map(([k,x])=>String(k)+': '+(x&&typeof x==='object'?JSON.stringify(x):String(x))).join(' · ');return String(v)};
  function assertView(){return model.role==='staff'||model.role==='admin'}
  function allow(tab){return assertView()&&(tab==='orders'||tab==='contacts'||model.role==='admin')}
  const errorMsg=e=>e instanceof Error?e.message:'Không thể hoàn tất thao tác.';
  async function request(path,method='GET',payload){
    const options={method,credentials:'same-origin',cache:'no-store',headers:{Accept:'application/json'}};
    if(payload!==undefined){options.headers['Content-Type']='application/json';options.body=JSON.stringify(payload)}
    if(method!=='GET'&&model.csrf)options.headers['X-CSRF-Token']=model.csrf;
    let res;try{res=await fetch(path,options)}catch(_){const err=new Error(method==='GET'?'Mất kết nối. Hãy kiểm tra mạng và tải lại.':'Mất kết nối trước khi nhận kết quả. Đóng hộp thoại và làm mới để kiểm tra, không gửi lại ngay.');err.uncertain=method!=='GET';throw err}
    let body=null;try{body=await res.json()}catch(_){}
    if(!res.ok||body==null){const error=new Error(body?.message||(res.status===401?'Phiên đăng nhập đã hết hạn.':res.status===403?'Bạn không có quyền thực hiện thao tác này.':'Không thể xác nhận kết quả từ máy chủ.'));error.status=res.status;error.uncertain=method!=='GET'&&(res.status>=500||body===null);throw error}
    return body;
  }
  function setGate(title,msg,action){model.seq++;$('workspace').hidden=true;$('sidebar').hidden=true;const gate=$('gate');gate.hidden=false;gate.replaceChildren(el('h1','',title),el('p','',msg));if(action)gate.append(action)}
  function tell(text,isError=false){const n=$('notice');n.textContent=text;n.hidden=!text;n.className=isError?'error':''}
  function renderNav(){
    const tabs=$('tabs');tabs.replaceChildren();Object.keys(page).filter(allow).forEach(key=>{const a=anchor('', '#'+key,'nav-link'+(key===model.tab?' active':''));if(key===model.tab)a.setAttribute('aria-current','page');add(a,icon(page[key].icon),el('span','',page[key].label));tabs.append(a)});
    $('scope-note').textContent=model.role==='admin'?'Quản trị cửa hàng và tài khoản.':'Đơn đang chờ và đơn được giao.';
  }
  function metric(label,val,index){const glyphs=({orders:['bag','clock','box'],contacts:['contact','clock','users'],products:['box','check','tag'],promotions:['tag','check','clock'],users:['users','guard','check'],audit:['audit','users','clock']})[model.tab]||['bag','clock','check'];return add(el('div','metric'),add(el('span','metric-icon'),icon(glyphs[index])),add(el('div'),el('small','',label),el('b','',val)))}
  function renderStats(){const rows=model.rows;const count=(pred)=>num(rows.filter(pred).length);
    const stats={
      orders:()=>[['Tổng trong hàng đợi',num(rows.length)],['Chờ xác nhận',count(r=>r.status==='pending')],['Đang giao',count(r=>r.status==='shipping')]],
      contacts:()=>[['Yêu cầu đã tải',num(rows.length)],['Chờ tiếp nhận',count(r=>r.status==='open')],['Đang xử lý',count(r=>r.status==='assigned')]],
      products:()=>[['Sản phẩm',num(rows.length)],['Đang mở bán',count(r=>r.active!==false)],['Hết hàng',count(r=>Number(r.stock)===0)]],
      promotions:()=>[['Chương trình',num(rows.length)],['Đang bật',count(r=>r.enabled===true)],['Đang tắt',count(r=>r.enabled===false)]],
      users:()=>[['Tài khoản',num(rows.length)],['Nhân viên',count(r=>r.role==='staff')],['Quản trị',count(r=>r.role==='admin')]],
      audit:()=>[['Hoạt động đã tải',num(rows.length)],['Người thực hiện',num(new Set(rows.map(r=>r.actor).filter(x=>x!=null)).size)],['Loại hoạt động',num(new Set(rows.map(r=>r.action).filter(Boolean)).size)]]
    };
    $('summary').replaceChildren(...stats[model.tab]().map(([k,v],i)=>metric(k,v,i)));
  }
  function renderFilters(){
    const root=$('filters'),views=$('filter-views');root.replaceChildren();views.replaceChildren();views.hidden=true;
    const search=el('input');search.type='search';search.placeholder=page[model.tab].find;search.setAttribute('aria-label',page[model.tab].find);search.value=model.text;search.addEventListener('input',()=>{model.text=search.value;paintRows()});
    root.append(add(el('div','search-field'),icon('search'),search));
    const choices={orders:Object.entries(statusLabels),contacts:Object.entries(contactsStatus),products:[['active','Đang mở bán'],['inactive','Đang ẩn'],['out','Hết hàng']],promotions:[['on','Đang bật'],['off','Đang tắt']],users:Object.entries(roles).filter(([k])=>k!=='guest')};
    let select=null;
    const change=value=>{model.filter=value;if(select)select.value=value;views.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.value===value)));paintRows()};
    if(choices[model.tab]){
      select=el('select');select.setAttribute('aria-label','Lọc danh sách');select.add(new Option('Tất cả', ''));choices[model.tab].forEach(([v,t])=>select.add(new Option(t,v)));select.value=model.filter;select.addEventListener('change',()=>change(select.value));root.append(add(el('div','select-field'),select));
    }
    if(model.tab==='orders'||model.tab==='contacts'){
      const section=add(el('div','view-list'));section.setAttribute('role','group');section.setAttribute('aria-label','Chế độ xem theo trạng thái');
      for(const [value,label] of [['','Tất cả'],...choices[model.tab]]){
        const count=value?model.rows.filter(o=>o.status===value).length:model.rows.length;
        const view=btn(label,()=>change(value),'view-button');view.dataset.value=value;view.setAttribute('aria-pressed',String(model.filter===value));view.append(el('span','view-count',num(count)));section.append(view);
      }views.append(section);views.hidden=false;
    }
    const ctr=el('span','','');ctr.id='count';ctr.setAttribute('aria-live','polite');root.append(ctr);
  }
  function filtered(){
    const search=clean(model.text),f=model.filter,tab=model.tab;
    return model.rows.filter(r=>{
      if(f&&(((tab==='orders'||tab==='contacts')&&r.status!==f)||(tab==='users'&&r.role!==f)||(tab==='products'&&((f==='active'&&r.active===false)||(f==='inactive'&&r.active!==false)||(f==='out'&&Number(r.stock)!==0)))||(tab==='promotions'&&((f==='on')!==!!r.enabled))))return false;
      const values={contacts:[r.id,contactKinds[r.kind],contactsStatus[r.status]],orders:[idOf(r),r.recipient,r.status,sLabel(r.status)],products:[r.name,r.sku,r.category,r.brand],promotions:[r.name,r.promo_code],users:[r.name,r.email,roles[r.role]],audit:[r.actor,r.target,r.action]};
      return !search||values[tab].some(x=>clean(x).includes(search));
    });
  }
  function dataTable(headers,rows){const table=el('table'),head=el('thead'),hr=el('tr'),body=el('tbody');
    headers.forEach(h=>{const th=el('th','',h);th.scope='col';hr.append(th)});head.append(hr);
    rows.forEach(cells=>{const tr=el('tr');cells.forEach((c,i)=>{const td=el('td');td.dataset.label=headers[i];td.append(c instanceof Node?c:String(c??'—'));tr.append(td)});body.append(tr)});return add(table,head,body)}
  function paintRows(){
    if(!assertView())return;const r=filtered(),tab=model.tab,host=$('data');host.replaceChildren();
    if($('count'))$('count').textContent=num(r.length)+' kết quả';
    if(!r.length){const state=el('div','empty');state.append(el('strong','',model.text||model.filter?'Không có kết quả phù hợp.':'Chưa có dữ liệu.'),el('p','',model.text||model.filter?'Thử thay đổi từ khóa hoặc bộ lọc.':tab==='orders'?'Đơn mới sẽ xuất hiện ở đây sau khi khách xác nhận.':'Danh sách sẽ hiển thị sau khi có bản ghi.'));host.append(state);return}
    if(tab==='orders'){host.append(dataTable(['Đơn hàng','Người nhận','Trạng thái','Tổng tiền','Thao tác'],r.map(o=>[
      block(idOf(o),time(o.created_at)),block(o.recipient||'Chưa hiển thị',o.assigned_to?'Đã phân công':'Chưa phân công'),badge(sLabel(o.status),'status-dot '+(o.status==='pending'?'wait':o.status==='cancelled'?'bad':o.status==='shipping'?'blue':'')),money(o.total_vnd),btn('Xem đơn',()=>orderDialog(o))
    ])))}
    if(tab==='contacts'){host.append(dataTable(['Yêu cầu','Loại liên hệ','Trạng thái','Thao tác'],r.map(x=>[block(x.id,time(x.created_at)),contactKinds[x.kind]||x.kind,badge(contactsStatus[x.status]||x.status,x.status==='open'?'wait':''),btn('Xem yêu cầu',()=>contactDialog(x))])))}
    if(tab==='products'){host.append(dataTable(['Sản phẩm','Giá bán','Tồn kho','Hiển thị','Thao tác'],r.map(p=>[block(p.name,p.sku),money(p.price_vnd??p.list_price_vnd),num(p.stock),badge(p.active===false?'Đang ẩn':'Mở bán',p.active===false?'bad':''),btn('Chỉnh sửa',()=>productDialog(p))])))}
    if(tab==='promotions'){host.append(dataTable(['Chương trình','Bắt đầu','Kết thúc','Trạng thái','Thao tác'],r.map(p=>[block(p.name||p.promo_code,p.promo_code),String(p.start||'—').slice(0,10),String(p.end||'—').slice(0,10),badge(p.enabled?'Đang bật':'Đang tắt',p.enabled?'':'bad'),btn('Điều chỉnh',()=>promoDialog(p))])))}
    if(tab==='users'){host.append(dataTable(['Tài khoản','Vai trò','Thao tác'],r.map(u=>[block(u.name||u.email,u.email),badge(roles[u.role]||u.role),String(u.id)===String(model.user.id)?el('span','dim','Tài khoản của bạn'):btn('Đổi quyền',()=>roleDialog(u))])))}
    if(tab==='audit'){host.append(dataTable(['Thời điểm','Người thực hiện','Hành động','Đối tượng','Chi tiết'],r.map(a=>[time(a.created_at),linkTxt(a.actor),linkTxt(a.action),linkTxt(a.target),btn('Xem',()=>auditDialog(a))])))}
  }
  async function load(clear=false){
    if(!allow(model.tab))return;const stamp=++model.seq,tab=model.tab,meta=page[tab];if(clear){model.text='';model.filter='';tell('')}
    $('sidebar').hidden=false;$('workspace').hidden=false;$('gate').hidden=true;renderNav();$('title').textContent=meta.title;$('desc').textContent=meta.desc;
    $('crumb').textContent=model.role==='admin'?'SudoCode / Quản trị':'SudoCode / Vận hành';$('sheet-title').textContent=meta.list;$('section-kicker').textContent=meta.kicker;document.title=meta.title+' · Sudo Market';
    $('toolbar-actions').replaceChildren();if(tab==='products')$('toolbar-actions').append(btn('Thêm sản phẩm',()=>productDialog(null),'btn small'));
    $('summary').replaceChildren();$('data').replaceChildren(el('div','loading','Đang tải dữ liệu…'));$('data').setAttribute('aria-busy','true');$('filters').replaceChildren();$('filter-views').hidden=true;$('refresh').disabled=true;
    try{const payload=await request(meta.endpoint);if(stamp!==model.seq)return;if(!Array.isArray(payload.items))throw new Error('Máy chủ trả về danh sách không đúng định dạng.');
      model.rows=payload.items;renderStats();renderFilters();paintRows();
    }catch(e){if(stamp!==model.seq)return;model.rows=[];if(e.status===401){model.user=null;model.role='guest';setGate('Phiên đã hết hạn','Đăng nhập lại để mở khu vận hành.',loginLink());return}
      if(e.status===403){await verifyFreshAccess();if(!allow(tab)||model.seq!==stamp)return}
      const ui=el('div','alert error');add(ui,el('p','',errorMsg(e)),btn('Thử tải lại',()=>load()));$('data').replaceChildren(ui)
    }finally{if(stamp===model.seq){$('refresh').disabled=false;$('data').removeAttribute('aria-busy')}}
  }
  function openDialog(kicker,title){$('dialog-type').textContent=kicker;$('dialog-title').textContent=title;$('dialog-error').hidden=true;$('dialog-body').replaceChildren();const d=$('editor');if(!d.open)d.showModal();return $('dialog-body')}
  function detailRows(entries){const n=el('dl','detail-list');entries.forEach(([k,v])=>add(n,el('dt','',k),el('dd','',v??'—')));return n}
  function confirmBox(label,preview,callback){const group=el('div');group.append(el('p','callout',preview));const b=btn(label,()=>callback(b),'btn');return add(group,add(el('div','button-row'),b))}
  async function mutate(button,path,method,payload,success){
    if(model.mutation)return;model.mutation=true;const body=$('dialog-body'), controls=[...body.querySelectorAll('button,input,select,textarea')],original=controls.map(n=>n.disabled);
    controls.forEach(n=>n.disabled=true);$('dialog-close').disabled=true;button.setAttribute('aria-busy','true');$('dialog-error').hidden=true;
    try{await request(path,method,payload);$('editor').close();tell(success);await load()}
    catch(e){
      if(e.status===401){$('editor').close();await start();return}
      if(e.status===403){try{await verifyFreshAccess()}catch(_){}}
      const out=$('dialog-error');out.hidden=false;out.textContent=errorMsg(e);
      if(!e.uncertain){controls.forEach((n,i)=>n.disabled=original[i])}else{out.textContent+=' Đóng hộp thoại rồi làm mới danh sách trước khi thao tác tiếp.'}
    }finally{model.mutation=false;$('dialog-close').disabled=false;button.removeAttribute('aria-busy')}
  }
  function orderDialog(o){
    const oid=idOf(o),body=openDialog('Chi tiết đơn hàng','Đơn '+oid),rows=[['Trạng thái',sLabel(o.status)],['Thời điểm',time(o.created_at)],['Tổng đơn',money(o.total_vnd)]];
    if(o.recipient)rows.push(['Người nhận',o.recipient]);if(o.phone)rows.push(['Điện thoại',o.phone]);if(o.address)rows.push(['Địa chỉ',detailText(o.address)]);
    body.append(add(el('section','detail-card'),el('h3','','Tổng quan đơn'),detailRows(rows)));if(o.needs_confirmation_call)body.append(el('p','callout','Đơn COD này cần gọi xác nhận theo chính sách.'));
    if(safeArray(o.items).length){const list=el('ul','lines');for(const it of o.items)list.append(add(el('li','detail-line'),el('span','',String(it.name||it.sku)+' × '+num(it.qty??it.quantity)),el('b','',money(it.line_total_vnd))));body.append(add(el('section','detail-card'),el('h3','','Sản phẩm'),list))}
    if(safeArray(o.timeline).length){const history=el('ol','event-stream');for(const t of o.timeline)history.append(add(el('li'),el('b','',sLabel(t.status)),el('span','',time(t.created_at||t.at))));body.append(add(el('section','detail-card'),el('h3','','Mốc xử lý'),history));}
    if(safeArray(o.requests).length){
      const kinds={support:'Hỗ trợ',exchange:'Đổi hàng',return:'Trả hàng',address_change:'Đổi địa chỉ'},state={open:'Chờ xử lý',resolved:'Đã xử lý',rejected:'Đã từ chối'};
      body.append(el('h3','','Yêu cầu sau mua'));const list=el('ul','lines');
      for(const x of o.requests){const row=el('li');row.append(block((kinds[x.type]||x.type||'Yêu cầu')+' · '+(state[x.status]||x.status),x.message));
        if(x.id&&x.status==='open'&&(o.assigned_to||model.role==='admin')){
          const controls=el('div','state-ops');for(const [value,label] of [['resolved','Đánh dấu đã xử lý'],['rejected','Từ chối']])controls.append(btn(label,()=>{
            const b=openDialog('Xác nhận yêu cầu',label);
            b.append(confirmBox(label,'Yêu cầu '+x.id+' của đơn '+oid+'. Đây là ghi nhận kết quả xử lý, không tự thay đổi địa chỉ, thực hiện hoàn tiền hay đổi hàng.',button=>mutate(button,'/api/staff/requests/'+encodeURIComponent(x.id),'POST',{status:value},'Đã ghi nhận kết quả yêu cầu.')));
          }));row.append(controls);
        }list.append(row)
      }body.append(list);
    }
    if(!o.assigned_to&&o.status==='pending'){body.append(el('p','dim','Tiếp nhận để xem thông tin giao hàng và phụ trách đơn.'));body.append(confirmBox('Tiếp nhận đơn','Giao đơn này cho tài khoản đang đăng nhập; trạng thái đơn chưa thay đổi.',b=>mutate(b,'/api/staff/orders/'+encodeURIComponent(oid),'PATCH',{action:'claim'},'Đã tiếp nhận đơn '+oid+'.')))}
    const states=(nextStates[o.status]||[]).filter(s=>model.role==='admin'||o.assigned_to||!((s==='cancelled')||(s==='confirmed'&&o.needs_confirmation_call)));if(!states.length)return;
    const form=el('form');const sel=el('select');sel.add(new Option('Chọn trạng thái tiếp theo…',''));states.forEach(s=>sel.add(new Option(actions[s]||s,s)));sel.required=true;form.append(field('Cập nhật trạng thái',sel));
    const b=el('button','btn','Xem xác nhận');b.type='submit';form.append(add(el('div','button-row'),b));form.addEventListener('submit',e=>{e.preventDefault();const s=sel.value;if(!states.includes(s))return;const box=openDialog('Xác nhận thao tác',actions[s]);box.append(confirmBox(actions[s], 'Đơn '+oid+': '+sLabel(o.status)+' → '+sLabel(s)+'. '+(s==='confirmed'&&o.needs_confirmation_call?'Chỉ xác nhận sau khi đã gọi cho khách kiểm tra đơn COD. ':'')+'Thao tác sẽ được ghi nhận.',button=>mutate(button,'/api/staff/orders/'+encodeURIComponent(oid),'PATCH',{status:s},'Đã cập nhật đơn '+oid+'.')))});body.append(form)
  }
  function contactDialog(t){
    const b=openDialog('Chuyển tiếp từ AI',String(t.id));const rows=[['Yêu cầu',contactKinds[t.kind]||t.kind],['Trạng thái',contactsStatus[t.status]||t.status],['Tạo lúc',time(t.created_at)]];
    if(t.customer_name)rows.push(['Khách hàng',t.customer_name]);if(t.contact_phone)rows.push(['Điện thoại liên hệ',t.contact_phone]);if(t.preferred_at)rows.push(['Thời điểm mong muốn',time(t.preferred_at)]);if(t.topic)rows.push(['Lời nhắn',t.topic]);
    b.append(detailRows(rows));if(t.status==='open')b.append(confirmBox('Tiếp nhận yêu cầu','Nhận phụ trách yêu cầu; hệ thống không tự gọi hay gửi tin cho khách.',x=>mutate(x,'/api/staff/chat-requests/'+encodeURIComponent(t.id),'PATCH',{action:'claim'},'Đã tiếp nhận yêu cầu.')));
    if(t.status==='assigned'&&(t.assigned_to===model.user.id||model.role==='admin'))b.append(confirmBox('Đánh dấu đã xử lý','Chỉ ghi nhận sau khi nhân viên thực sự xử lý yêu cầu của khách.',x=>mutate(x,'/api/staff/chat-requests/'+encodeURIComponent(t.id),'PATCH',{action:'resolve'},'Đã cập nhật yêu cầu.')));
  }
  function field(label,input,wide=false){const wrap=el('label','field'+(wide?' wide':''));return add(wrap,el('span','',label),input)}
  function input(t,v='',req=false){const f=el('input');f.type=t;f.value=v??'';f.required=req;return f}
  function productDialog(p){
    if(model.role!=='admin')return;const body=openDialog('Danh mục',p?'Chỉnh sửa sản phẩm':'Thêm sản phẩm'),form=el('form'),grid=el('div','form-grid');
    const sku=input('text',p?.sku,true),name=input('text',p?.name,true),category=input('text',p?.category,true),brand=input('text',p?.brand),
    price=input('number',p?.price_vnd??p?.list_price_vnd,true),stock=input('number',p?.stock,true),media=input('text',p?.image_url??''),active=input('checkbox');
    sku.disabled=!!p;stock.disabled=!!p?.variants?.length;active.checked=p?.active!==false;active.disabled=!!p?.attributes?.discontinued;
    price.min='0';price.step='1';stock.min='0';stock.step='1';[sku,name,category,brand].forEach(n=>n.maxLength=200);media.placeholder='Đường dẫn ảnh được duyệt';media.maxLength=1200;
    add(grid,field('Mã SKU',sku),field('Danh mục',category),field('Tên sản phẩm',name,true),field('Thương hiệu',brand,true),field('Giá bán (₫)',price),field('Tồn kho',stock),field('Đường dẫn ảnh (không bắt buộc)',media,true));
    const visibility=add(el('label','check'),active,el('span','','Hiển thị trong cửa hàng'));const save=el('button','btn',p?'Lưu thay đổi':'Tạo sản phẩm');save.type='submit';
    body.append(el('p','dim',p?'Thay đổi chỉ áp dụng cho cửa hàng; dữ liệu gốc BTC được giữ nguyên.':'Chỉ thêm sản phẩm được phép kinh doanh trong danh mục.'));
    add(form,grid);if(p)add(form,visibility);add(form,add(el('div','button-row'),save));body.append(form);
    form.addEventListener('submit',e=>{e.preventDefault();if(!form.reportValidity())return;
      const data={name:name.value.trim(),category:category.value.trim(),brand:brand.value.trim(),price_vnd:Number(price.value)};if(!stock.disabled)data.stock=Number(stock.value);if(!data.name){name.focus();return}
      if(!p)data.sku=sku.value.trim();else data.active=active.checked;
      if(p){for(const key of Object.keys(data)){if(data[key]===p[key])delete data[key]}}
      if(media.value.trim()!==(p?.image_url||''))data.image_url=media.value.trim();if(p&&!Object.keys(data).length){$('dialog-error').hidden=false;$('dialog-error').textContent='Chưa có thay đổi để lưu.';return}
      mutate(save,'/api/admin/products'+(p?'/'+encodeURIComponent(p.sku):''),p?'PATCH':'POST',data,p?'Đã lưu sản phẩm.':'Đã thêm sản phẩm.');
    });
    const variants=safeArray(p?.variants).filter(v=>v&&typeof v==='object');if(variants.length){body.append(el('h3','','Biến thể'),el('p','dim','Chọn biến thể để chỉnh số lượng tồn riêng.'));const list=el('div','state-ops');variants.forEach(v=>{const sku=v.variant_sku||v.sku;if(sku)list.append(btn(String(sku)+' · '+num(v.stock),()=>variantDialog(p,v)))});body.append(list)}
  }
  function variantDialog(p,v){const sku=v.variant_sku||v.sku,b=openDialog('Biến thể',String(sku)),f=el('form'),stock=input('number',v.stock,true),oldPrice=Number(p.price_vnd)+Number(v.price_delta_vnd||0),price=input('number',oldPrice,true);
    for(const n of [stock,price]){n.min='0';n.step='1'}const save=el('button','btn','Lưu biến thể');save.type='submit';add(f,field('Số lượng tồn',stock),field('Giá bán biến thể (₫)',price),add(el('div','button-row'),save));b.append(el('p','dim',p.name),f);
    f.onsubmit=e=>{e.preventDefault();if(!f.reportValidity())return;const data={};if(Number(stock.value)!==v.stock)data.stock=Number(stock.value);if(Number(price.value)!==oldPrice)data.price_vnd=Number(price.value);if(!Object.keys(data).length){$('dialog-error').hidden=false;$('dialog-error').textContent='Chưa có thay đổi để lưu.';return}mutate(save,'/api/admin/products/'+encodeURIComponent(sku),'PATCH',data,'Đã lưu biến thể.')}}
  function roleDialog(u){
    if(model.role!=='admin'||String(u.id)===String(model.user.id))return;const body=openDialog('Phân quyền','Đổi vai trò'),f=el('form'),sel=el('select');
    ['customer','staff','admin'].forEach(k=>sel.add(new Option(roles[k],k)));sel.value=u.role;const save=el('button','btn','Xem xác nhận');save.type='submit';
    add(f,field('Vai trò mới',sel),add(el('div','button-row'),save));body.append(block(u.name||u.email,u.email),f);f.onsubmit=e=>{e.preventDefault();const role=sel.value;if(role===u.role){$('dialog-error').hidden=false;$('dialog-error').textContent='Vai trò không thay đổi.';return}
      const box=openDialog('Xác nhận phân quyền','Cập nhật quyền truy cập');box.append(confirmBox('Xác nhận đổi quyền',String(u.email||u.name)+': '+(roles[u.role]||u.role)+' → '+roles[role]+'.',x=>mutate(x,'/api/admin/users/'+encodeURIComponent(u.id),'PATCH',{role},'Đã cập nhật vai trò.')))};
  }
  function promoDialog(p){if(model.role!=='admin')return;const code=p.promo_code;const b=openDialog('Khuyến mãi',String(code));b.append(detailRows([['Chương trình',p.name??code],['Hiện tại',p.enabled?'Đang bật':'Đang tắt']]));b.append(confirmBox(p.enabled?'Tắt mã':'Bật mã',p.enabled?'Giao dịch mới sẽ không dùng được mã trong cửa hàng.':'Mã chỉ áp dụng nếu thỏa điều kiện BTC.',x=>mutate(x,'/api/admin/promotions/'+encodeURIComponent(code),'PATCH',{enabled:!p.enabled},'Đã cập nhật khuyến mãi.')))}
  function auditDialog(a){const b=openDialog('Nhật ký','Chi tiết hoạt động');b.append(detailRows([['Thời điểm',time(a.created_at)],['Người thực hiện',linkTxt(a.actor)],['Hành động',linkTxt(a.action)],['Đối tượng',linkTxt(a.target)]]),el('p','dim',detailText(a.detail)))}
  function loginLink(){const to=location.pathname==='/admin'?'/admin':'/staff';return anchor('Đăng nhập', '/account?next='+encodeURIComponent(to))}
  function accessGate(){
    if(!model.user){setGate('Đăng nhập để tiếp tục','Khu vực này chỉ dành cho nhân viên và quản trị viên.',loginLink());return false}
    if(!assertView()||(location.pathname==='/admin'&&model.role!=='admin')){setGate('Bạn không có quyền vào khu vực này.',model.role==='staff'?'Đăng nhập hiện tại chỉ có quyền xử lý đơn được giao.':'Dùng tài khoản nhân viên hoặc quản trị để truy cập.',model.role==='staff'?anchor('Mở hàng đợi nhân viên','/staff'):anchor('Về cửa hàng','/'));return false}
    return true;
  }
  async function verifyFreshAccess(){const res=await request('/api/session');model.user=res.user??null;model.role=res.user?.role||res.role||'guest';model.csrf=res.csrf_token||'';$('who').textContent=model.user?(roles[model.role]||model.role):roles.guest;if(!accessGate()&&$('editor').open)$('editor').close()}
  function chosenTab(){const k=location.hash.slice(1);return Object.prototype.hasOwnProperty.call(page,k)&&allow(k)?k:'orders'}
  async function start(){try{await verifyFreshAccess();if(!accessGate())return;model.tab=chosenTab();await load(true)}catch(e){setGate('Chưa mở được khu vận hành',errorMsg(e),btn('Thử lại',start,'btn'))}}
  $('refresh').onclick=()=>load();$('nav-toggle').onclick=()=>{const isOpen=$('nav').classList.toggle('open');$('nav-toggle').setAttribute('aria-expanded',String(isOpen))};
  $('dialog-close').onclick=()=>$('editor').close();$('editor').addEventListener('cancel',e=>{if(model.mutation)e.preventDefault()});
  window.addEventListener('hashchange',()=>{if(!assertView())return;model.tab=chosenTab();$('nav').classList.remove('open');$('nav-toggle').setAttribute('aria-expanded','false');if($('editor').open)$('editor').close();load(true)});
  start();
})();
