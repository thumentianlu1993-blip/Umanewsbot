'use strict';
// 独立只读赛事浏览器；认证文件由部署包提供，禁止通用代理和登录写操作。
const MAX_BYTES=2*1024*1024;
function validateUrl(value){
 if(typeof value!=='string'||value.length>2048)throw Error('url_rejected');
 const u=new URL(value);
 const pmh=u.hostname==='www.geny.com'&&u.pathname.startsWith('/course/')&&u.search==='?orga=PMH';
 if(u.protocol!=='https:'||u.username||u.password||u.port||(u.search&&!pmh)||u.hash||/%2f|%5c|%2e|\\/i.test(u.pathname))throw Error('url_rejected');
 const valid=u.hostname==='www.geny.com'
  ? /^\/(?:programme\/\d{4}-\d{2}-\d{2}(?:\/orga\/PMH)?|course\/\d+-\d{4}-\d{2}-\d{2}-[^/]+\/(?:partants-pronostics|arrivee-rapports))$/.test(u.pathname)
  : u.hostname==='www.france-galop.com'&&/^\/fr\/(?:course\/detail\/\d{4}\/[PO]\/[A-Za-z0-9=]+|courses\/pattern-listed)$/.test(u.pathname);
 if(!valid)throw Error('url_rejected');
 return u;
}
async function collect(url,chromium){
 const target=validateUrl(url),began=Date.now();
 // Geny白名单页面会在同一主页面执行一次重载；不开放其他URL或子框架导航。
 const maxDocuments=target.hostname==='www.geny.com'?2:1;
 const browser=await chromium.launch({headless:true,timeout:10000,chromiumSandbox:process.platform==='linux'});
 const deadline=setTimeout(()=>browser.close().catch(()=>{}),Math.max(1,30000-(Date.now()-began)));
 let requests=0,documents=0,documentRequests=0,denied='';
 try{
  const options={serviceWorkers:'block',acceptDownloads:false,timezoneId:'Europe/Paris',locale:'fr-FR',viewport:{width:1440,height:1000}};
  if(target.hostname==='www.france-galop.com'&&process.env.FRANCE_GALOP_STORAGE_STATE)options.storageState=process.env.FRANCE_GALOP_STORAGE_STATE;
  const context=await browser.newContext(options);
  await context.route('**/*',async route=>{
   const req=route.request();let u;try{u=new URL(req.url());}catch{return route.abort();}
   if(denied||Date.now()-began>30000||u.origin!==target.origin||!['GET','HEAD'].includes(req.method())||!['document','script','xhr','fetch'].includes(req.resourceType()))return route.abort();
   if(req.resourceType()==='document'){
    if(u.href!==target.href||req.frame().parentFrame()||++documents>maxDocuments){denied='navigation_rejected';return route.abort();}
    documentRequests=0;
   }
   if(++requests>96*maxDocuments||++documentRequests>96){denied='request_limit';return route.abort();}
   return route.continue();
  });
  const page=await context.newPage();page.setDefaultTimeout(20000);
  const response=await page.goto(url,{waitUntil:'domcontentloaded'});
  if(response?.status()!==200||denied)throw Error(denied||'upstream_'+response?.status());
  if(page.url()!==url)throw Error('navigation_rejected');
  if(target.pathname.includes('/course/')){
   try{
    await page.waitForFunction(()=>document.querySelector('table tr td')||document.body.innerText.includes('ARRIVÉE DÉFINITIVE')||document.body.innerText.includes('AUCUNE LISTE DIFFUSABLE'),null,{timeout:15000});
   }catch(error){
    // 先等完整表格。无表时也允许已识别的法国赛日页提供时间，身份仍由后端核验。
    if(error.name!=='TimeoutError')throw error;
    if(target.hostname==='www.france-galop.com'){
     const text=await page.innerText('body',{timeout:1000});
     if(!/\d+(?:ème|ère|er)\([PO]\/\s*\d+\),\s*—\s*\d{2}\/\d{2}\/\d{4}\s+\d{2}h\d{2},/.test(text)
       || !/\bARRIVEE (?:NON ENREGISTREE|OFFICIELLE)\s*:/.test(text))throw error;
    }else if(!(target.hostname==='www.geny.com'
      &&target.pathname.endsWith('/arrivee-rapports')
      &&/^Arrivée et rapports (?:de la course|du Quinté\+) .+ \| Geny$/.test(await page.title())))throw error;
   }
  }
  const title=await page.title();
  if(/Access Denied|captcha|sign in|se connecter|connexion|authentification/i.test(title))throw Error('login_or_challenge_required');
  const html=await page.evaluate(()=>{
   const clone=document.documentElement.cloneNode(true);
   clone.querySelectorAll('script,style,link,iframe,noscript,svg,img,input,form').forEach(el=>el.remove());
   const meta=document.createElement('meta');meta.name='source-timezone';meta.content='Europe/Paris';clone.querySelector('head').append(meta);
   return '<!DOCTYPE html>'+clone.outerHTML;
  });
  if(denied)throw Error(denied);
  if(page.url()!==url)throw Error('navigation_rejected');
  if(Buffer.byteLength(html)>MAX_BYTES||Date.now()-began>30000)throw Error('response_limit');
  return {url,final_url:page.url(),html,navigation_count:documents,resource_requests:requests,
   observed_at:new Date().toISOString(),elapsed_ms:Date.now()-began};
 }finally{clearTimeout(deadline);await browser.close();}
}
module.exports={collect,validateUrl,MAX_BYTES};
