/* Sudo Market customer UI. Prices, stock, eligibility and orders come from the commerce API. */
(() => {
'use strict';
const $ = (s,root=document)=>root.querySelector(s), $$=(s,root=document)=>Array.from(root.querySelectorAll(s)),
 esc = v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
 money=v=>Number.isFinite(Number(v))&&v!=null?new Intl.NumberFormat('vi-VN',{style:'currency',currency:'VND',maximumFractionDigits:0}).format(Number(v)):'Chưa có giá',
 enc=encodeURIComponent, urlSku=sku=>'/products/'+enc(sku),
 number=v=>Number.isFinite(Number(v))?Number(v):0,
 params=new URLSearchParams(location.search), main=$('#main'), path=location.pathname.replace(/\/$/,'')||'/';
let session={user:null,role:'guest'}, cart={count:0,items:[]}, toastTimer;
const catNames={'gia-dung':'Gia dụng','thoi-trang':'Thời trang','me-be':'Mẹ & bé','may-loc-khong-khi':'Máy lọc không khí','may-loc-nuoc':'Máy lọc nước','noi-chien':'Nồi chiên','quat':'Quạt','giay':'Giày','ao-khoac':'Áo khoác','phu-kien':'Phụ kiện','combo':'Combo'};
const attrNames={room_area_m2:'Diện tích phòng (m²)',features:'Đặc điểm',warranty_months:'Bảo hành (tháng)',child_safe_lock:'Khóa trẻ em',return_days:'Đổi trả (ngày)',material:'Chất liệu',stages:'Số lõi lọc',max_weight_kg:'Tải trọng tối đa (kg)',volume_ml:'Dung tích (ml)',successor_sku:'Mẫu thay thế',bundle_of:'Thành phần combo',saving_vnd:'Tiết kiệm (đ)'};
const colors={den:'Đen',trang:'Trắng',xam:'Xám',xanh:'Xanh',navy:'Xanh navy',be:'Be',do:'Đỏ'};
const statuses={open:'Chờ hỗ trợ',resolved:'Đã giải quyết',pending:'Chờ xử lý',submitted:'Chờ xử lý',pending_confirmation:'Chờ xác nhận',pending_callback:'Chờ gọi xác nhận',confirmed:'Đã xác nhận',processing:'Đang xử lý',packing:'Đang đóng gói',shipped:'Đang giao',shipping:'Đang giao',delivered:'Đã giao',completed:'Hoàn tất',cancelled:'Đã huỷ',canceled:'Đã huỷ',returned:'Đã trả hàng'};
const clabel=c=>String(c||'Khác').split('/').map(seg=>catNames[seg]||seg).join(' / ');
const fold=s=>String(s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/đ/gi,'d').toLowerCase();
const day=s=>{if(!s)return '';const d=new Date(s);return Number.isNaN(d.getTime())?String(s):new Intl.DateTimeFormat('vi-VN',{dateStyle:'short',timeStyle:'short'}).format(d)};
class ApiError extends Error{constructor(text,status,code){super(text);this.status=status;this.code=code}}
async function api(path,{method='GET',body,headers={},...rest}={}){
 const url=new URL(path,location.origin); if(url.origin!==location.origin || !url.pathname.startsWith('/api/'))throw new Error('Đường dẫn dịch vụ không hợp lệ.');
 const h={Accept:'application/json',...headers}; if(body!==undefined){h['Content-Type']='application/json'} if(method!=='GET'&&session.csrf_token)h['X-CSRF-Token']=session.csrf_token;
 let r;try{r=await fetch(url,{...rest,method,headers:h,credentials:'same-origin',body:body===undefined?undefined:typeof body==='string'?body:JSON.stringify(body)})}catch(_){throw new ApiError('Không kết nối được cửa hàng. Vui lòng kiểm tra mạng rồi thử lại.',0,'network')}
 let data={};try{data=await r.json()}catch(_){throw new ApiError('Dịch vụ không trả về dữ liệu hợp lệ.',r.status,'invalid_response')}
 if(!r.ok)throw new ApiError(typeof data.message==='string'?data.message:'Yêu cầu không thành công ('+r.status+').',r.status,data.error);
 return data;
}
function message(s){const e=$('#toast');e.textContent=s;clearTimeout(toastTimer);toastTimer=setTimeout(()=>{e.textContent=''},3100)}
function alertAt(el,s,error=true){if(!el)return;el.textContent=s;el.classList.toggle('err',error);el.setAttribute('role',error?'alert':'status')}
function once(el,task,err){if(!el||el.disabled)return;el.disabled=true;return Promise.resolve().then(task).catch(e=>(err||message)(e.message||'Đã có lỗi xảy ra.')).finally(()=>{if(el.isConnected)el.disabled=false})}
function empty(title,note,action=''){return '<div class="empty"><h3>'+esc(title)+'</h3><p>'+esc(note)+'</p>'+action+'</div>'}
function bread(label){return '<p class="path"><a href="/">Trang chủ</a> <span aria-hidden="true"> / </span> '+esc(label)+'</p>'}
function btn(href,label,kind=''){return '<a class="btn '+kind+'" href="'+esc(href)+'">'+esc(label)+'</a>'}
function accountLink(){const here=location.pathname+location.search;return '/account?next='+enc(here)}
function safeNext(s){try{const u=new URL(s||'/account',location.origin);return u.origin===location.origin&&['/cart','/checkout','/orders','/','/account','/staff','/admin'].includes(u.pathname)?u.pathname+u.search:'/account'}catch(_){return '/account'}}
function mediaFor(p){
 const supplied=String(p.image_url||'').trim(); if(supplied){try{const u=new URL(supplied,location.origin);if((u.protocol==='https:'||(u.origin===location.origin&&u.protocol==='http:'))&&!u.username&&!u.password)return {url:u.href,illustration:false}}catch(_){}}
 const c=p.category||'',s=p.sku||'';let k='accessory';
 if(c.includes('may-loc-khong-khi')||s==='SKU-BDL-AIR')k='air';else if(c.includes('may-loc-nuoc'))k='water';else if(c.includes('/quat'))k='fan';else if(c.includes('noi-chien'))k='fryer';else if(c.includes('/giay'))k='shoe';else if(c.includes('ao-khoac'))k='coat';else if(s.startsWith('SKU-MB-STR'))k='baby';
 return {url:'/static/media/'+k+'.svg',illustration:true};
}
function art(p){const m=mediaFor(p);return '<div class="art" data-tone="'+(p.category?.startsWith('thoi-trang')?'wear':p.category?.startsWith('me-be')?'baby':'home')+'"><img loading="lazy" src="'+esc(m.url)+'" alt="'+esc((m.illustration?'Minh họa danh mục: ':'')+(p.name||p.sku))+'">'+(m.illustration?'<small>Minh họa</small>':'')+'</div>'}
function stockLabel(p){return !p.active||p.attributes?.discontinued?'Ngừng bán':p.in_stock?'Còn hàng':'Hết hàng'}
function productCard(p){
 const sale=!!(p.active&&p.in_stock&&!p.attributes?.discontinued),varies=!!p.variants?.length;
 const quick=sale?(varies?'<a class="card-quick" href="'+urlSku(p.sku)+'" aria-label="Chọn biến thể '+esc(p.name)+'">Chọn mẫu <span aria-hidden="true">›</span></a>':'<button type="button" class="card-quick" data-add="'+esc(p.sku)+'" aria-label="Thêm '+esc(p.name)+' vào giỏ">Thêm <span aria-hidden="true">+</span></button>'):'<a class="card-quick unavailable" href="'+urlSku(p.sku)+'">Xem <span aria-hidden="true">›</span></a>';
 return '<article class="product"><a class="product-image-link" href="'+urlSku(p.sku)+'" aria-label="Xem '+esc(p.name)+'">'+art(p)+'</a><div class="inner"><div class="pmeta"><span>'+esc(p.brand||clabel(p.category))+'</span><span class="stock '+(sale?'':'out')+'">'+stockLabel(p)+'</span></div><h3><a href="'+urlSku(p.sku)+'">'+esc(p.name)+'</a></h3><div class="cardfoot"><span class="price">'+money(p.price_vnd??p.list_price_vnd)+'</span>'+quick+'</div><button type="button" class="link-button card-compare" data-compare="'+esc(p.sku)+'" aria-label="So sánh '+esc(p.name)+'">+ So sánh</button></div></article>';
}
function paintUser(){const a=$('#account-link');a.textContent=session.user?(session.user.name||'Tài khoản'):'Đăng nhập';a.title=session.user?'Mở tài khoản':'Đăng nhập hoặc tạo tài khoản';window.dispatchEvent(new CustomEvent('sudoshop:session',{detail:session}))}
async function getSession(){session=await api('/api/session');paintUser();return session}
function paintCount(c){cart=c;$('#cart-count').textContent=String(c.count??c.items?.reduce((a,i)=>a+number(i.qty),0)??0);window.dispatchEvent(new CustomEvent('sudoshop:cart',{detail:c}))}
async function refreshCart(){const c=await api('/api/cart');paintCount(c);return c}
async function addToCart(sku,quantity=1){const c=await api('/api/cart',{method:'POST',body:{sku,qty:quantity}});if(Array.isArray(c.items))paintCount(c);else await refreshCart();message('Đã thêm vào giỏ hàng.');return cart}
window.SudoShop={api,mediaFor,refreshCart,addToCart,getSession:()=>session};
const COMPARE_KEY='sudo_market_compare_v1',validSku=s=>typeof s==='string'&&s.length>0&&s.length<=100&&!s.includes(',');
let compareList=[];try{const raw=JSON.parse(localStorage.getItem(COMPARE_KEY)||'[]');if(Array.isArray(raw))compareList=[...new Set(raw.filter(validSku))].slice(0,3)}catch(_){}
function compareHref(ids){return '/?compare='+ids.map(enc).join(',')}
function paintCompare(){
 let tray=$('#compare-tray');if(!tray){tray=document.createElement('aside');tray.id='compare-tray';tray.className='compare-tray';tray.setAttribute('aria-label','Sản phẩm đã chọn để so sánh');$('.store-head').after(tray)}
 tray.hidden=compareList.length===0||!['/',''].includes(path)&&!path.startsWith('/products/')||params.has('compare');
 tray.innerHTML='<div class="wrap compare-inner"><span>Đã chọn <strong>'+compareList.length+'/3</strong> sản phẩm</span>'+btn(compareHref(compareList),'Mở bảng so sánh','lime')+'<button type="button" class="link-button" data-clear-compare>Bỏ chọn</button></div>';
 $$('[data-compare]').forEach(b=>{const on=compareList.includes(b.dataset.compare);b.setAttribute('aria-pressed',String(on));b.textContent=on?'✓ Đã chọn so sánh':'+ So sánh'});
}
function saveCompare(){try{localStorage.setItem(COMPARE_KEY,JSON.stringify(compareList))}catch(_){}paintCompare()}
function toggleCompare(sku){if(!validSku(sku))return false;const i=compareList.indexOf(sku);if(i!==-1){compareList.splice(i,1);message('Đã bỏ khỏi bảng so sánh.')}else if(compareList.length>=3){message('Có thể so sánh tối đa 3 sản phẩm. Bỏ một sản phẩm để chọn thêm.');return false}else{compareList.push(sku);message('Đã chọn để so sánh.')}saveCompare();return compareList.includes(sku)}
window.SudoShop.toggleCompare=toggleCompare;
document.addEventListener('click',e=>{const b=e.target.closest('[data-compare],[data-clear-compare]');if(!b)return;if(b.hasAttribute('data-clear-compare')){compareList=[];saveCompare()}else toggleCompare(b.dataset.compare)});
async function comparePage(){const ids=[...new Set((params.get('compare')||'').split(',').filter(validSku))].slice(0,3);const products=await Promise.all(ids.map(s=>api('/api/products/'+enc(s)).catch(()=>null))),good=products.filter(Boolean);
 if(!good.length){main.innerHTML=bread('So sánh')+empty('Chưa có sản phẩm để so sánh','Chọn tối đa ba sản phẩm từ danh mục.',btn('/#danh-muc','Chọn sản phẩm'));return}
 compareList=good.map(p=>p.sku);saveCompare();
 const rows=[['Giá niêm yết',p=>money(p.price_vnd??p.list_price_vnd)],['Tình trạng',p=>stockLabel(p)],['Thương hiệu',p=>p.brand||'—'],['Danh mục',p=>clabel(p.category)],...Array.from(new Set(good.flatMap(p=>Object.keys(p.attributes||{})))).filter(k=>!['discontinued','successor_sku'].includes(k)).map(k=>[attrNames[k]||k,p=>{const v=p.attributes?.[k];return v==null?'—':v===true?'Có':v===false?'Không':Array.isArray(v)?v.join(', '):String(v)}])];
 main.innerHTML=bread('So sánh sản phẩm')+tradeIntro('Công cụ chọn mua','So sánh sản phẩm','Đối chiếu giá niêm yết, tình trạng hàng và thông số từ catalog.')+
  `<div class="trade-compare-actions"><span class="tag">${good.length}/3 sản phẩm</span>${btn('/#danh-muc','Chọn thêm / đổi sản phẩm','line')}</div>
  <section class="compare-scroll trade-compare" aria-label="Bảng so sánh" tabindex="0"><table class="compare-table"><thead><tr><th scope="col">Thông số</th>${good.map(p=>`<th scope="col"><a href="${urlSku(p.sku)}">${art(p)}<span>${esc(p.name)}</span></a><small>${esc(p.brand||clabel(p.category))}</small></th>`).join('')}</tr></thead><tbody>${rows.map(([label,get])=>`<tr><th scope="row">${esc(label)}</th>${good.map(p=>`<td>${esc(get(p))}</td>`).join('')}</tr>`).join('')}</tbody></table></section>`+(good.length<products.length?'<p class="note">Một sản phẩm trong liên kết không còn khả dụng.</p>':'')+'<p class="sub trade-compare-hint">“—” nghĩa là catalog chưa cung cấp thông tin. Trên điện thoại, vuốt ngang bảng để xem thêm.</p>';
}

const departments=[
 {category:'gia-dung/may-loc-khong-khi', label:'Máy lọc không khí', art:'air', tone:'sage'},
 {category:'gia-dung/may-loc-nuoc', label:'Máy lọc nước', art:'water', tone:'blue'},
 {category:'gia-dung/noi-chien', label:'Nồi chiên', art:'fryer', tone:'sand'},
 {category:'gia-dung/quat', label:'Quạt', art:'fan', tone:'sage'},
 {category:'thoi-trang/giay', label:'Giày', art:'shoe', tone:'sand'},
 {category:'me-be', label:'Mẹ & bé', art:'baby', tone:'blush'}
];
const sectionHref=(param,value)=>'/?'+param+'='+enc(value)+'#danh-muc';
const navArrow='<span aria-hidden="true">↗</span>';
const landingPick=['SKU-AP-Y','SKU-FAN-SEN','SKU-SN-RUN1','SKU-MB-STR1'];
function hero(){
 return '<section class="market-hero" aria-labelledby="hero-title"><div class="market-hero-copy"><p class="hero-kicker"><span></span> GIA DỤNG · THỜI TRANG · MẸ &amp; BÉ</p><h1 id="hero-title">Chọn đúng món.<br>Cho mỗi ngày.</h1><p>So sánh sản phẩm theo nhu cầu, xem giá và tồn kho trước khi đặt.</p><div class="actions">'+btn('#danh-muc','Khám phá cửa hàng','hero-primary')+'<button type="button" class="btn hero-secondary" data-open-chat>✦ Hỏi trợ lý AI</button></div></div><div class="market-hero-media"><div class="market-hero-tint" aria-hidden="true"><img class="market-hero-photo" alt="" src="/static/media/market-hero.webp" width="1050" height="700" fetchpriority="high"></div><div class="market-hero-note">ẢNH MINH HỌA DANH MỤC</div></div></section>';
}
function departmentTiles(items){
 const picks=departments.map(c=>({...c,count:items.filter(p=>p.category===c.category||p.category.startsWith(c.category+'/')).length})).filter(c=>c.count);
 if(!picks.length)return '';
 return '<section class="market-section" aria-labelledby="department-title"><div class="market-section-head"><div><span class="eyebrow">Tìm theo nhu cầu</span><h2 id="department-title">Danh mục mua sắm</h2></div><a class="market-link" href="#danh-muc">Tất cả sản phẩm '+navArrow+'</a></div><div class="department-tiles">'+picks.map(c=>'<a class="department-tile" data-tone="'+c.tone+'" href="'+sectionHref('category',c.category)+'"><div class="department-art"><img alt="" src="/static/media/'+c.art+'.svg" width="120" height="90"></div><strong>'+esc(c.label)+'</strong><span>'+c.count+' sản phẩm</span></a>').join('')+'</div></section>';
}
function frontShelf(items){
 const picks=landingPick.map(sku=>items.find(p=>p.sku===sku&&p.active&&p.in_stock)).filter(Boolean);
 if(!picks.length)return '';
 return '<section class="market-section" aria-labelledby="shelf-title"><div class="market-section-head"><div><span class="eyebrow">Khám phá nhanh</span><h2 id="shelf-title">Gợi ý từ cửa hàng</h2></div><a class="market-link" href="#danh-muc">Xem danh mục '+navArrow+'</a></div><div class="market-shelf" id="front-shelf">'+picks.map(productCard).join('')+'</div></section>';
}
function localCatalogQuery(p,q){
 const bag=fold([p.name,p.brand,p.sku,clabel(p.category),p.category].join(' '));
 return fold(q).trim().split(/\s+/).filter(Boolean).every(w=>bag.includes(w));
}
async function home(){
 const d=await api('/api/catalog'),items=d.items||[];
 let q=(params.get('q')||'').trim().slice(0,150),group=params.get('group')||'',cat=params.get('category')||'',stock=params.get('in_stock')==='1',ceiling=params.get('max')||'',area=params.get('area')||'',size=params.get('size')||'',brand=params.get('brand')||'',sort=params.get('sort')||'default';
 const groups=[...new Set(items.map(p=>(p.category||'').split('/')[0]).filter(Boolean))];
 if(group&&!groups.includes(group))group='';
 if(cat&&!items.some(p=>p.category===cat))cat='';
 if(cat&&!group)group=cat.split('/')[0];
 const landing=!q&&!group&&!cat&&!stock&&!ceiling&&!area&&!size&&!brand&&sort==='default';
 $('#hdr-q').value=q;
 $('#catalog-suggestions').innerHTML=[...new Set(items.map(p=>p.name))].slice(0,100).map(name=>'<option value="'+esc(name)+'"></option>').join('');
 const sorts='<option value="default">Mặc định</option><option value="price-up">Giá tăng dần</option><option value="price-down">Giá giảm dần</option><option value="name">Tên A–Z</option>';
 main.classList.toggle('market-landing',landing);
 main.innerHTML=(landing?hero()+departmentTiles(items)+frontShelf(items):bread(q?'Tìm kiếm':'Danh mục'))+'<section id="danh-muc" class="market-catalog" aria-labelledby="catalog-title"><div class="market-section-head"><div><span class="eyebrow">Danh mục cửa hàng</span>'+(landing?'<h2 id="catalog-title">Tất cả sản phẩm</h2>':'<h1 id="catalog-title">'+(q?'Kết quả tìm kiếm':'Mua sắm theo danh mục')+'</h1>')+'</div><span class="sub catalog-total" id="result-count" aria-live="polite"></span></div><div class="chipbar" id="groups" aria-label="Nhóm ngành hàng"></div><div class="catalog-shell"><details class="filters" '+(innerWidth>800?'open':'')+'><summary><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M7 12h10m-7 5h4"/></svg> Bộ lọc <span id="filter-count"></span></summary><div id="filters" class="fields"></div></details><div class="catalog-results"><div class="catalog-tools"><span class="query-tag" id="query-tag"></span><label class="sub">Sắp xếp <select id="sort" aria-label="Sắp xếp sản phẩm">'+sorts+'</select></label></div><div class="applied-filters" id="applied-filters" aria-label="Bộ lọc đang áp dụng"></div><div class="grid" id="product-grid"></div></div></div></section>';
 const groupEl=$('#groups'),filters=$('#filters'),grid=$('#product-grid'),sortEl=$('#sort'),applied=$('#applied-filters');
 sortEl.value=sort; if(!sortEl.value){sort='default';sortEl.value=sort;}
 const option=(v,text,sel)=>'<option value="'+esc(v)+'" '+(v===sel?'selected':'')+'>'+esc(text)+'</option>';
 function setUrl(){
  const u=new URL(location.href);
  for(const [k,v] of Object.entries({q,group,category:cat,in_stock:stock?'1':'',max:ceiling,area,size,brand,sort:sort==='default'?'':sort})){
   if(v)u.searchParams.set(k,v);else u.searchParams.delete(k);
  }
  history.replaceState(null,'',u.pathname+u.search+u.hash);
 }
 function redraw(){
  const searched=items.filter(p=>!q||localCatalogQuery(p,q));
  const gitems=items.filter(p=>!group||p.category.split('/')[0]===group);
  const cats=[...new Set(gitems.map(p=>p.category))].sort((a,b)=>clabel(a).localeCompare(clabel(b),'vi'));
  if(cat&&!cats.includes(cat))cat='';
  const citems=gitems.filter(p=>!cat||p.category===cat);
  const gcounts=new Map(groups.map(g=>[g,searched.filter(p=>p.category.split('/')[0]===g).length]));
  groupEl.innerHTML=['',...groups].map(g=>'<button type="button" class="chip" data-group="'+esc(g)+'" aria-pressed="'+(g===group)+'">'+esc(g?clabel(g):'Tất cả')+' <span>'+(g?gcounts.get(g):searched.length)+'</span></button>').join('');
  const showArea=cat.includes('may-loc-khong-khi'),withSizes=cat.includes('giay')||cat.includes('ao-khoac');
  const brands=[...new Set(citems.map(p=>p.brand).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'vi'));
  if(!showArea)area='';if(!withSizes)size='';if(brand&&!brands.includes(brand))brand='';
  const sizes=[...new Set(citems.flatMap(p=>(p.variants||[]).map(v=>String(v.size)).filter(s=>s!=='undefined'&&s!=='null'&&s!=='')))].sort((a,b)=>a.localeCompare(b,'vi',{numeric:true}));
  if(size&&!sizes.includes(size))size='';
  const capOptions=['500000','1000000','3000000','6000000','10000000'];
  if(ceiling&&!capOptions.includes(ceiling))ceiling='';
  const areaOptions=['12','25','30','40','45','60'];
  if(area&&!areaOptions.includes(area))area='';
  filters.innerHTML='<label>Loại sản phẩm<select id="fcat">'+option('','Tất cả loại',cat)+cats.map(x=>option(x,clabel(x),cat)).join('')+'</select></label><label>Thương hiệu<select id="fbrand">'+option('','Tất cả thương hiệu',brand)+brands.map(b=>option(b,b,brand)).join('')+'</select></label><label>Mức giá tối đa<select id="fmax">'+option('','Không giới hạn',ceiling)+capOptions.map(v=>option(v,money(v),ceiling)).join('')+'</select></label>'+(showArea?'<label>Diện tích phòng<select id="farea">'+option('','Tất cả',area)+areaOptions.map(v=>option(v,v+' m² trở lên',area)).join('')+'</select></label>':'')+(withSizes?'<label>Kích cỡ<select id="fsize">'+option('','Tất cả size',size)+sizes.map(v=>option(v,v,size)).join('')+'</select></label>':'')+'<label class="check"><input type="checkbox" id="fstock" '+(stock?'checked':'')+'> Chỉ còn hàng</label><button type="button" id="clear-filter" class="btn soft">Xóa bộ lọc</button>';
  const facet=[['category',cat&&clabel(cat)],['brand',brand],['max',ceiling&&'Đến '+money(ceiling)],['area',area&&'Từ '+area+' m²'],['size',size&&'Size '+size],['stock',stock&&'Còn hàng']].filter(([,label])=>label);
  $('#filter-count').textContent=facet.length?facet.length+' đang bật':'';
  applied.innerHTML=facet.map(([key,label])=>'<button type="button" data-clear-facet="'+key+'" aria-label="Bỏ bộ lọc '+esc(label)+'">'+esc(label)+' <span aria-hidden="true">×</span></button>').join('');
  const matches=citems.filter(p=>(!brand||p.brand===brand)&&(!stock||p.in_stock)&&(!ceiling||number(p.price_vnd??p.list_price_vnd)<=number(ceiling))&&(!area||number(p.attributes?.room_area_m2)>=number(area))&&(!size||p.variants?.some(v=>String(v.size)===size&&(!stock||number(v.stock)>0)))&&(!q||localCatalogQuery(p,q)));
  if(sort==='price-up'||sort==='price-down'){const sign=sort==='price-up'?1:-1;matches.sort((a,b)=>sign*((a.price_vnd??a.list_price_vnd)-(b.price_vnd??b.list_price_vnd)))}
  else if(sort==='name')matches.sort((a,b)=>a.name.localeCompare(b.name,'vi'));
  $('#result-count').textContent=matches.length+' sản phẩm';
  $('#query-tag').textContent=q?'Từ khóa: “'+q+'”':cat?clabel(cat):group?clabel(group):'Tất cả danh mục';
  grid.classList.toggle('grid',!!matches.length);
  grid.innerHTML=matches.length?matches.map(productCard).join(''):empty('Không tìm thấy sản phẩm','Thử bỏ bớt bộ lọc hoặc tìm theo tên sản phẩm khác.',btn('/#danh-muc','Xem tất cả','line'));
  $$('.departments a').forEach(a=>{
   const tab=new URL(a.href,location.origin);
   const selected=tab.searchParams.get('group');
   if((selected&&selected===group)||(!selected&&!q&&!group&&a.classList.contains('department-all')))a.setAttribute('aria-current','page');
   else a.removeAttribute('aria-current');
  });
  setUrl();paintCompare();
 }
 groupEl.addEventListener('click',e=>{
  const b=e.target.closest('[data-group]');if(!b)return;
  group=b.dataset.group;cat='';area='';size='';brand='';redraw();
  groupEl.querySelector('[aria-pressed=true]')?.focus();
 });
 filters.addEventListener('change',e=>{
  const id=e.target.id;
  if(id==='fcat')cat=e.target.value;
  if(id==='fmax')ceiling=e.target.value;
  if(id==='fbrand')brand=e.target.value;
  if(id==='fstock')stock=e.target.checked;
  if(id==='farea')area=e.target.value;
  if(id==='fsize')size=e.target.value;
  redraw();$('#'+id)?.focus();
 });
 filters.addEventListener('click',e=>{
  if(e.target?.id!=='clear-filter')return;
  group=cat=ceiling=area=size=brand='';stock=false;redraw();$('#clear-filter').focus();
 });
 applied.addEventListener('click',e=>{
  const hit=e.target.closest('[data-clear-facet]');if(!hit)return;
  if(hit.dataset.clearFacet==='category')cat='';
  if(hit.dataset.clearFacet==='brand')brand='';
  if(hit.dataset.clearFacet==='max')ceiling='';
  if(hit.dataset.clearFacet==='area')area='';
  if(hit.dataset.clearFacet==='size')size='';
  if(hit.dataset.clearFacet==='stock')stock=false;
  redraw();(applied.querySelector('button')||$('.filters summary')).focus();
 });
 sortEl.addEventListener('change',e=>{sort=e.target.value;redraw()});
 main.addEventListener('click',e=>{
  const b=e.target.closest('[data-add]');
  if(b)once(b,()=>addToCart(b.dataset.add));
 });
 redraw();
 if(location.hash==='#danh-muc')$('#danh-muc').scrollIntoView();
}
function variantTitle(v){return [v.size&&'Size '+v.size,v.color&&(colors[v.color]||v.color)].filter(Boolean).join(' · ')||v.variant_sku||v.sku}
function tradeValue(v){return v===true?'Có':v===false?'Không':Array.isArray(v)?v.join(', '):typeof v==='object'?Object.entries(v).map(([x,y])=>x+': '+y).join(', '):v}
function tradeProgress(current){
 const stages=[['Giỏ hàng','/cart'],['Giao hàng & thanh toán','/checkout'],['Theo dõi đơn','/orders']];
 return `<nav class="trade-progress" aria-label="Các bước mua hàng"><ol>${stages.map(([label,url],i)=>
   `<li${i===current?' aria-current="step"':''} class="${i<current?'is-done':''}"><span aria-hidden="true" class="trade-progress-num">${i<current?'✓':i+1}</span>${i<current?btn(url,label,'trade-progress-back'):'<span>'+label+'</span>'}</li>`).join('')}</ol></nav>`;
}
function tradeIntro(kicker,title,copy){
 return `<div class="trade-intro"><span class="eyebrow">${esc(kicker)}</span><h1 class="page-title">${esc(title)}</h1><p class="sub">${esc(copy)}</p></div>`;
}
async function detail(sku){
 const p=await api('/api/products/'+enc(sku)),vs=p.variants||[],attrs=p.attributes||{},allowed=p.active&&p.in_stock&&!attrs.discontinued;
 document.title=p.name+' · Sudo Market';
 const vals=Object.entries(attrs).filter(([k,v])=>k!=='discontinued'&&k!=='successor_sku'&&v!==null&&v!=='');
 const keyFacts=[attrs.room_area_m2?['Diện tích phù hợp',attrs.room_area_m2+' m²']:null, typeof attrs.child_safe_lock==='boolean'?['Khóa trẻ em',tradeValue(attrs.child_safe_lock)]:null, attrs.warranty_months?['Bảo hành',attrs.warranty_months+' tháng']:null].filter(Boolean);
 main.innerHTML=bread(clabel(p.category))+`<article class="trade-detail"><div class="detail trade-detail-grid">
  <div class="trade-media">${art(p)}<div class="trade-media-caption"><b>${esc(p.brand||clabel(p.category))}</b><span>${esc(clabel(p.category))}</span></div></div>
  <div class="panel trade-buy"><div class="trade-buy-top"><span class="eyebrow">${esc(p.brand||clabel(p.category))}</span><span class="tag${allowed?' trade-in-stock':' trade-no-stock'}" id="p-stock" role="status">${stockLabel(p)}</span></div>
  <h1 class="page-title">${esc(p.name)}</h1><p class="sku">Mã sản phẩm: ${esc(p.sku)}</p>
  <div class="trade-price-box"><span>Giá niêm yết</span><strong class="price big" id="p-price">${money(p.price_vnd??p.list_price_vnd)}</strong></div>
  ${keyFacts.length?`<dl class="trade-highlights">${keyFacts.map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>`:''}
  <form id="buy" class="fields trade-buy-form"><div class="trade-choices">
  ${vs.length?`<label>Chọn biến thể<select name="variant" required><option value="">Chọn size / màu</option>${vs.map(v=>`<option value="${esc(v.variant_sku||v.sku)}" ${v.stock<=0?'disabled':''}>${esc(variantTitle(v))}${v.stock<=0?' · Hết hàng':''}</option>`).join('')}</select></label>`:''}
  <label>Số lượng<input name="qty" type="number" min="1" max="${esc(p.stock)}" step="1" value="1" required ${allowed?'':'disabled'}></label></div>
  <div class="trade-buy-actions"><button class="btn" id="p-add" ${!allowed?'disabled':''}>Thêm vào giỏ</button>
  <button type="button" class="btn line" data-open-chat>Hỏi trợ lý AI</button><button type="button" class="btn soft" data-compare="${esc(p.sku)}">+ So sánh</button></div>
  <div class="inline-alert" id="p-err"></div></form>
  ${attrs.successor_sku?`<div class="trade-note">Mẫu này đã ngừng bán. ${btn(urlSku(attrs.successor_sku),'Xem mẫu thay thế','soft')}</div>`:''}
  <div class="trade-consider"><a href="#trade-specs">Thông số kỹ thuật</a><span>Phí giao và giá cuối được xác nhận khi đặt hàng.</span></div>
  </div></div>
  <section class="panel trade-specs" id="trade-specs"><span class="eyebrow">Thông tin từ catalog</span><h2>Thông tin sản phẩm</h2><dl class="specs">${vals.length?vals.map(([k,v])=>`<div><dt>${esc(attrNames[k]||k)}</dt><dd>${esc(tradeValue(v))}</dd></div>`).join(''):`<div><dt>Mã sản phẩm</dt><dd>${esc(p.sku)}</dd></div>`}</dl></section></article>`;
 const form=$('#buy'),q=form.elements.qty,sel=form.elements.variant;
 function selected(){return sel?vs.find(v=>(v.variant_sku||v.sku)===sel.value):null}
 if(sel)sel.addEventListener('change',()=>{const v=selected();q.max=String(v?.stock??p.stock);if(number(q.value)>number(q.max))q.value='1';$('#p-price').textContent=money(number(p.price_vnd??p.list_price_vnd)+number(v?.price_delta_vnd));$('#p-stock').textContent=v?'Còn '+number(v.stock)+' ở biến thể này':stockLabel(p)});
 form.addEventListener('submit',e=>{e.preventDefault();if(!allowed||!form.reportValidity())return;once($('#p-add'),async()=>{const v=selected();await addToCart(v?(v.variant_sku||v.sku):p.sku,Number(q.value));alertAt($('#p-err'),'Đã thêm vào giỏ. Bạn có thể tiếp tục chọn sản phẩm hoặc mở Giỏ để xem lại.',false)},s=>alertAt($('#p-err'),s))});
}
function tradeThumb(i){
 const m=mediaFor(i), title=i.name||i.sku;
 return `<a class="trade-thumb" href="${urlSku(i.parent_sku||i.sku)}" aria-label="Xem ${esc(title)}"><img loading="lazy" src="${esc(m.url)}" alt="">${m.illustration?'<span>Minh họa</span>':''}</a>`;
}
function cartItems(items){return items.map(i=>`<div class="cart-row trade-cart-row">
 ${tradeThumb(i)}<div class="cart-info"><a href="${urlSku(i.parent_sku||i.sku)}"><b>${esc(i.name||i.sku)}</b></a><small>${esc(i.sku)} · ${money(i.price_vnd)}/sp</small></div>
 <div class="stepper"><button type="button" data-change="-1" data-sku="${esc(i.sku)}" aria-label="Giảm số lượng ${esc(i.name)}" ${i.qty<=1?'disabled':''}>−</button><output aria-label="Số lượng">${number(i.qty)}</output><button type="button" data-change="1" data-sku="${esc(i.sku)}" aria-label="Tăng số lượng ${esc(i.name)}">+</button></div>
 <span class="price trade-line-price">${money(i.line_total_vnd)}</span><button type="button" data-remove="${esc(i.sku)}" class="link-button trade-remove" aria-label="Bỏ ${esc(i.name)} khỏi giỏ">Bỏ</button></div>`).join('')}
async function cartPage(){await refreshCart();function show(){main.innerHTML=bread('Giỏ hàng')+tradeProgress(0)+tradeIntro('Giỏ mua sắm','Giỏ hàng của bạn','Sản phẩm thêm từ cửa hàng và trợ lý nằm trong cùng một giỏ.')+
 (cart.items.length?`<div class="cols trade-cols"><section class="panel trade-items"><div class="trade-card-head"><h2>Sản phẩm đã chọn</h2><span class="tag">${number(cart.count)} sản phẩm</span></div>${cartItems(cart.items)}<div class="inline-alert" id="cart-err"></div></section><aside class="panel trade-summary"><div class="trade-card-head"><h2>Tóm tắt giỏ hàng</h2></div>
 <div class="price-lines"><div><span>Số lượng</span><b>${number(cart.count)}</b></div><div class="trade-total"><span>Tạm tính</span><b>${money(cart.subtotal_vnd)}</b></div></div>
 <p class="trade-note">Phí giao, ưu đãi và điều kiện COD được xác nhận ở bước tiếp theo.</p><div class="stack">${btn('/checkout','Tiến hành đặt hàng')}${btn('/#danh-muc','Tiếp tục mua sắm','line')}</div></aside></div>`:empty('Giỏ hàng đang trống','Sản phẩm thêm từ cửa hàng hoặc trợ lý AI sẽ xuất hiện ở đây.',btn('/#danh-muc','Khám phá sản phẩm')))}
 show();main.addEventListener('click',e=>{const b=e.target.closest('[data-change],[data-remove]');if(!b)return;once(b,async()=>{const sku=b.dataset.remove||b.dataset.sku,row=cart.items.find(i=>i.sku===sku);if(!row)return;const del=!!b.dataset.remove,
 result=await api('/api/cart/'+enc(sku),del?{method:'DELETE'}:{method:'PATCH',body:{qty:row.qty+Number(b.dataset.change)}});if(Array.isArray(result.items))paintCount(result);else await refreshCart();if(!del){const candidates=$$('[data-change][data-sku]').filter(x=>x.dataset.sku===sku);(candidates.find(x=>x.dataset.change===b.dataset.change&&!x.disabled)||candidates.find(x=>!x.disabled))?.focus({preventScroll:true});}},s=>alertAt($('#cart-err'),s))});
 window.addEventListener('sudoshop:cart',show);
}
function requireLogin(name){main.innerHTML=bread(name)+empty('Đăng nhập để '+name.toLowerCase(),'Đơn hàng và thông tin giao nhận chỉ hiển thị cho chủ tài khoản.',btn(accountLink(),'Đăng nhập / Tạo tài khoản'))}
const summarizeLines=items=>'<div class="price-lines trade-quote-items">'+(items||[]).map(i=>'<div><span>'+esc(i.name||i.sku)+' × '+number(i.qty??i.quantity)+'</span><b>'+money(i.line_total_vnd??(number(i.price_vnd)*number(i.qty)))+'</b></div>').join('')+'</div>';
function fullQuote(q){const promos=Array.isArray(q.promotions)?q.promotions:[];
 const promoText=promos.map(v=>typeof v==='string'?v:(v.name||v.promo_code||v.code||v.type||'')).filter(Boolean).join(' · ');
 return '<div class="price-lines">'+(q.subtotal_vnd!=null?'<div><span>Tạm tính</span><b>'+money(q.subtotal_vnd)+'</b></div>':'')+(number(q.discount_vnd)>0?'<div><span>Khuyến mãi</span><b>− '+money(q.discount_vnd)+'</b></div>':'')+(q.shipping_vnd!=null?'<div><span>Phí giao</span><b>'+money(q.shipping_vnd)+'</b></div>':'')+'<hr class="divider"><div class="trade-total"><strong>Tổng cộng</strong><strong>'+money(q.total_vnd)+'</strong></div></div>'+(promoText?'<p class="sub">Ưu đãi: '+esc(promoText)+'</p>':'')+(q.needs_confirmation_call?'<p class="note">Đơn cần cuộc gọi xác nhận.</p>':'');
}
async function checkout(){
 if(!session.user){requireLogin('Đặt hàng');return}await refreshCart();if(!cart.items.length){main.innerHTML=bread('Đặt hàng')+empty('Chưa có sản phẩm để đặt','Hãy thêm sản phẩm vào giỏ trước khi thanh toán.',btn('/','Mở cửa hàng'));return}
 main.innerHTML=bread('Đặt hàng')+tradeProgress(1)+tradeIntro('Thanh toán khi nhận hàng','Kiểm tra & đặt hàng','Điền thông tin giao hàng, xem tổng tiền rồi xác nhận đơn COD.')+`<div class="cols trade-cols trade-checkout">
 <div class="trade-checkout-main"><section class="panel trade-ship-panel"><div class="trade-card-head"><h2><span class="trade-section-num">1</span>Thông tin giao hàng</h2></div>
 <form id="shipping" class="fields"><div class="trade-ship-fields"><label>Tên người nhận<input name="recipient" autocomplete="name" required maxlength="120" value="${esc(session.user.name||'')}"></label>
 <label>Số điện thoại<input name="phone" type="tel" autocomplete="tel" required maxlength="20" placeholder="Số điện thoại nhận hàng"></label></div>
 <label>Địa chỉ giao hàng<textarea name="address" autocomplete="street-address" rows="3" required minlength="5" maxlength="400" placeholder="Số nhà, đường, phường/xã, tỉnh/thành"></textarea></label>
 <label class="check"><input type="checkbox" name="local_delivery"> Giao nội thành (nếu áp dụng)</label>
 <button class="btn" id="quote-btn">Lấy báo giá COD</button><div id="ship-msg" class="inline-alert"></div></form></section>
 <section class="panel trade-payment"><h2>Phương thức thanh toán</h2><div><span class="trade-cod-icon" aria-hidden="true">₫</span><div><strong>COD · Thanh toán khi nhận hàng</strong><p class="sub">Điều kiện COD được kiểm tra khi lấy báo giá.</p></div></div></section></div>
 <section class="panel trade-summary"><div class="trade-card-head"><h2><span class="trade-section-num">2</span>Xác nhận đơn COD</h2><a class="trade-edit" href="/cart">Sửa giỏ</a></div><div id="quote-area" aria-live="polite" tabindex="-1">${summarizeLines(cart.items)}<p class="trade-note">Điền địa chỉ để xem tổng tiền và điều kiện COD.</p></div>
 <button type="button" id="place-btn" class="btn" hidden>Xác nhận đặt hàng COD</button><div class="inline-alert" id="order-msg"></div></section></div>`;
 let quote=null,key=null,ambiguous=false,placing=false;const form=$('#shipping'),qb=$('#quote-btn'),pb=$('#place-btn'),qa=$('#quote-area'),om=$('#order-msg');
 const data=()=>({recipient:form.elements.recipient.value.trim(),phone:form.elements.phone.value.trim(),address:form.elements.address.value.trim(),local_delivery:form.elements.local_delivery.checked});
 const resetQuote=()=>{if(placing||ambiguous)return;quote=null;key=null;pb.hidden=true;qa.innerHTML=summarizeLines(cart.items)+'<p class="trade-note">Lấy báo giá mới sau khi sửa thông tin.</p>';alertAt(om,'',false)};
 form.addEventListener('input',resetQuote);form.addEventListener('submit',e=>{e.preventDefault();if(!form.reportValidity()||ambiguous)return;once(qb,async()=>{quote=null;pb.hidden=true;const details=data();const q=await api('/api/checkout/quote',{method:'POST',body:details});
 if(JSON.stringify(details)!==JSON.stringify(data())){resetQuote();return}quote=q;key=globalThis.crypto?.randomUUID?.()||('checkout-'+Date.now()+'-'+Math.random().toString(36).slice(2));qa.innerHTML=summarizeLines(q.items||cart.items)+fullQuote(q)+'<p class="trade-note">Giao đến: '+esc(details.recipient)+' · '+esc(details.phone)+'<br>'+esc(details.address)+'</p>';pb.hidden=!q.cod_allowed||!q.quote_token;alertAt($('#ship-msg'),'Đã cập nhật báo giá.',false);if(window.matchMedia('(max-width: 640px)').matches)qa.focus();alertAt(om,q.cod_allowed?'':'Đơn này không đủ điều kiện COD. Vui lòng điều chỉnh giỏ hoặc liên hệ hỗ trợ.',!q.cod_allowed)},s=>alertAt($('#ship-msg'),s))});
 pb.addEventListener('click',()=>{if(!quote||placing||!form.reportValidity())return;once(pb,async()=>{placing=true;const args={...data(),payment:'COD',quote_token:quote.quote_token,idempotency_key:key};[...form.elements].forEach(e=>{e.disabled=true});alertAt(om,'Đang gửi xác nhận…',false);
 try{const o=await api('/api/checkout',{method:'POST',body:args});const id=o.order_id||o.id;if(!id)throw new ApiError('Chưa xác định được mã đơn.',0);location.assign('/orders?new='+enc(id))}
 catch(e){placing=false;const unknown=!e.status||e.status>=500||e.code==='invalid_response';if(unknown){ambiguous=true;alertAt(om,'Chưa rõ kết quả. Kiểm tra Đơn hàng trước; nếu cần, thử lại cùng mã xác nhận.',true);pb.textContent='Thử lại cùng mã xác nhận';if(!$('#check-orders')){const a=document.createElement('a');a.id='check-orders';a.href='/orders';a.textContent='Mở Đơn của tôi';a.className='btn line';om.after(a)}}else{ambiguous=false;[...form.elements].forEach(el=>{el.disabled=false});resetQuote();alertAt(om,e.message,true)}}})});
}
function accountFrame(body,signedIn=false){
 const aside='<aside class="account-aside"><p class="account-kicker">SUDO MARKET</p><h2>Mua sắm theo cách của bạn.</h2><p>Giỏ hàng và đơn mua được lưu trong tài khoản. Bạn có thể quay lại để theo dõi từng bước xử lý.</p><span class="account-aside-mark" aria-hidden="true"></span><a href="/#danh-muc">Khám phá cửa hàng <span aria-hidden="true">↗</span></a></aside>';
 return '<div class="account-layout'+(signedIn?' signed-in':'')+'"><section class="panel account-panel">'+body+'</section>'+aside+'</div>';
}
async function account(){const next=safeNext(params.get('next'));
 function show(mode='login'){
 if(session.user){const u=session.user,roleLabels={customer:'Khách hàng',admin:'Quản trị viên',staff:'Nhân viên vận hành'};
 main.innerHTML=bread('Tài khoản')+accountFrame('<span class="eyebrow">Thông tin tài khoản</span><h1 class="page-title">Tài khoản của tôi</h1><div class="account-identity"><span class="account-avatar" aria-hidden="true">'+esc((u.name||u.email||'S').trim().slice(0,1).toLocaleUpperCase('vi'))+'</span><div><strong>'+esc(u.name||u.email)+'</strong><small>'+esc(u.email)+'</small></div><span class="tag">'+esc(roleLabels[u.role]||u.role)+'</span></div><div class="stack account-actions">'+btn('/orders','Đơn của tôi')+(u.role==='admin'||u.role==='staff'?btn(u.role==='admin'?'/admin':'/staff','Mở khu vận hành','soft'):'')+btn('/cart','Xem giỏ hàng','soft')+'<button class="btn line" id="logout">Đăng xuất</button></div><div class="inline-alert" id="auth-err"></div>',true);
 $('#logout').addEventListener('click',e=>once(e.currentTarget,async()=>{await api('/api/auth/logout',{method:'POST',body:{}});await getSession();await refreshCart();show('login')},s=>alertAt($('#auth-err'),s)));return}
 const reg=mode==='register';main.innerHTML=bread('Tài khoản')+accountFrame('<span class="eyebrow">Tài khoản mua sắm</span><h1 class="page-title">'+(reg?'Tạo tài khoản':'Chào bạn trở lại')+'</h1><p class="sub">Đăng nhập để đặt COD và theo dõi đơn của riêng bạn.</p><div class="tabs"><button type="button" data-auth="login" class="tab '+(!reg?'selected':'')+'" aria-pressed="'+!reg+'">Đăng nhập</button><button type="button" data-auth="register" class="tab '+(reg?'selected':'')+'" aria-pressed="'+reg+'">Đăng ký</button></div><form id="auth" class="fields">'+(reg?'<label>Họ tên<input name="name" autocomplete="name" required maxlength="120"></label>':'')+'<label>Email<input type="email" name="email" autocomplete="username" required maxlength="254"></label><label>Mật khẩu<input type="password" name="password" autocomplete="'+(reg?'new-password':'current-password')+'" '+(reg?'minlength="8"':'')+' required></label>'+(reg?'<small class="sub">Dùng ít nhất 8 ký tự; không dùng mật khẩu của tài khoản khác.</small>':'')+'<button class="btn" id="sign-btn">'+(reg?'Tạo tài khoản khách hàng':'Đăng nhập')+'</button><div id="auth-err" class="inline-alert"></div></form>');
 $$('[data-auth]').forEach(b=>b.addEventListener('click',()=>show(b.dataset.auth)));const f=$('#auth');f.addEventListener('submit',e=>{e.preventDefault();if(!f.reportValidity())return;once($('#sign-btn'),async()=>{const data={email:f.elements.email.value.trim(),password:f.elements.password.value};if(reg)data.name=f.elements.name.value.trim();await api('/api/auth/'+(reg?'register':'login'),{method:'POST',body:data});await getSession();await refreshCart();if(session.user&&next!=='/account'){location.assign(next);return}if(!session.user&&reg){show('login');alertAt($('#auth-err'),'Đã tạo tài khoản. Vui lòng đăng nhập.',false);return}show()},s=>alertAt($('#auth-err'),s))});
 }show(params.get('mode')==='register'?'register':'login');
}
function orderDetails(o){const eligibleAddress=['pending','confirmed'].includes(o.status),eligibleReturn=o.status==='delivered';const status=statuses[o.status]||o.status,details=o.status_history||o.history||o.timeline||[],requests=o.requests||[];
 return '<div class="order-info"><div class="order-detail-grid"><section class="order-detail-card"><h3>Chi tiết thanh toán COD</h3>'+summarizeLines(o.items||[])+fullQuote(o)+'</section><section class="order-detail-card"><h3>Theo dõi đơn hàng</h3><p class="sub">Trạng thái hiện tại: <b>'+esc(status)+'</b></p>'+(details.length?'<ol class="order-timeline">'+details.map(x=>'<li><strong>'+esc(statuses[x.status]||x.status||x.to_status||'Cập nhật')+'</strong><small>'+esc(day(x.created_at||x.at))+'</small></li>').join('')+'</ol>':'<p class="sub">Chưa có mốc cập nhật khác.</p>')+'</section></div>'+(requests.length?'<section class="order-detail-card"><h3>Yêu cầu đã gửi</h3><ul class="order-requests">'+requests.map(r=>'<li>'+esc(r.message||r.type)+' · '+esc(statuses[r.status]||r.status||'Đã tiếp nhận')+'</li>').join('')+'</ul></section>':'')+'<details class="order-help"><summary>Gửi yêu cầu hỗ trợ</summary><form class="help-form fields" data-id="'+esc(o.order_id||o.id)+'"><label>Loại yêu cầu<select name="type"><option value="support">Hỗ trợ chung</option>'+(eligibleAddress?'<option value="address_change">Đề nghị đổi địa chỉ</option>':'')+(eligibleReturn?'<option value="exchange">Đề nghị đổi sản phẩm</option><option value="return">Đề nghị trả sản phẩm</option>':'')+'</select></label><label>Nội dung<textarea name="message" required minlength="3" maxlength="450" rows="2"></textarea></label><button class="btn soft">Gửi yêu cầu</button><small class="sub">Yêu cầu sẽ được nhân viên xem xét; trạng thái đơn không tự thay đổi.</small><div class="inline-alert help-feedback"></div></form></details></div>';
}
function orderBadge(o){const choice=['pending','confirmed','shipping','delivered','cancelled'].includes(o.status)?' '+o.status:'';return '<span class="tag order-badge'+choice+'">'+esc(statuses[o.status]||o.status)+'</span>'}
async function orders(){if(!session.user){requireLogin('Xem đơn hàng');return}const resp=await api('/api/orders'),items=resp.items||[],fresh=params.get('new');
 main.innerHTML=bread('Đơn của tôi')+'<section class="orders-page"><div class="order-page-head"><div><span class="eyebrow">Lịch sử mua sắm</span><h1 class="page-title">Đơn của tôi</h1><p class="sub">Theo dõi đơn COD và gửi yêu cầu hỗ trợ trong cùng một nơi.</p></div>'+btn('/','Mua sắm tiếp','line')+'</div>'+(fresh&&items.some(o=>String(o.order_id||o.id)===fresh)?'<p class="note" role="status">Đã tạo đơn <strong>'+esc(fresh)+'</strong>. Bạn có thể theo dõi tại đây.</p>':'')+(items.length?'<div class="order-list-head"><span>'+number(items.length)+' đơn hàng</span><span>Thanh toán khi nhận hàng</span></div><div class="order-stack">'+items.map(o=>'<details class="order" data-order="'+esc(o.order_id||o.id)+'"><summary><span class="order-code"><strong>'+esc(o.order_id||o.id)+'</strong><small>'+esc(day(o.created_at))+'</small></span>'+orderBadge(o)+'<span class="price order-price">'+money(o.total_vnd)+'</span><span class="order-arrow" aria-hidden="true"></span></summary><div class="order-body"></div></details>').join('')+'</div>':empty('Chưa có đơn hàng','Các đơn COD của tài khoản này sẽ xuất hiện tại đây.',btn('/#danh-muc','Khám phá sản phẩm')))+'</section>';
 async function populate(el){const body=$('.order-body',el);if(body.dataset.loaded)return;body.dataset.loaded='loading';body.innerHTML='<p class="sub">Đang tải chi tiết…</p>';try{const o=await api('/api/orders/'+enc(el.dataset.order));body.innerHTML=orderDetails(o);body.dataset.loaded='yes'}catch(e){delete body.dataset.loaded;body.innerHTML='<p class="inline-alert err">'+esc(e.message)+'</p>'}}
 $$('.order').forEach(el=>{el.addEventListener('toggle',()=>{if(el.open)populate(el)});if(fresh===el.dataset.order)el.open=true});
 main.addEventListener('submit',e=>{const f=e.target.closest('.help-form');if(!f)return;e.preventDefault();if(!f.reportValidity())return;const out=$('.help-feedback',f);once($('button',f),async()=>{await api('/api/orders/'+enc(f.dataset.id)+'/requests',{method:'POST',body:{type:f.elements.type.value,message:f.elements.message.value.trim()}});f.reset();alertAt(out,'Đã tiếp nhận yêu cầu hỗ trợ.',false)},s=>alertAt(out,s))});
}
async function boot(){
 try{await getSession();await refreshCart();if(path==='/')params.has('compare')?await comparePage():await home();else if(path.startsWith('/products/'))await detail(decodeURIComponent(path.slice('/products/'.length)));else if(path==='/cart')await cartPage();else if(path==='/checkout')await checkout();else if(path==='/orders')await orders();else if(path==='/account')await account();else main.innerHTML=empty('Không tìm thấy trang','Liên kết không còn tồn tại.',btn('/','Về cửa hàng'));paintCompare()}
 catch(e){main.innerHTML=empty(e.status===404?'Không tìm thấy nội dung':'Chưa tải được cửa hàng',e.message,btn(path==='/'?'/':location.pathname,'Thử tải lại','line')+' '+btn('/','Trang chủ'))}
}
main.addEventListener('error',e=>{const img=e.target;if(img.tagName!=='IMG'||img.dataset.mediaFail)return;img.dataset.mediaFail='1';img.src='/static/media/accessory.svg';img.alt='Hình minh họa thay thế';const a=img.closest('.art');if(a&&!a.querySelector('small')){const label=document.createElement('small');label.textContent='Minh họa';a.append(label)}},true);
boot();
})();
