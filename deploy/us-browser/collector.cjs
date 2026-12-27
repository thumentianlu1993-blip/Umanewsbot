'use strict';
// 美国官方目录只读浏览器：无个人会话、无登录、无通用代理。
const MAX_BYTES=2*1024*1024,MAX_PDF=2*1024*1024;
const NSA_INDEX='https://nationalsteeplechase.com/racing/';
function isPdf(value){return typeof value==='string'&&/^https:\/\/nationalsteeplechase\.com\/wp-content\/uploads\/[0-9]{4}\/(?:0[1-9]|1[0-2])\/[A-Za-z0-9_.-]+\.pdf$/.test(value);}
const URLS=new Set([
 'https://nationalsteeplechase.com/racing/',
 'https://www.nyra.com/belmont/racing/stakes-schedule/',
 'https://www.dmtc.com/horsemen/nomforms',
 'https://www.dmtc.com/horsemen/nominations'
]);
const dayPage = /^https:\/\/www\.(?:santaanita|gulfstreampark)\.com\/racing-information\/results\/\d{4}-\d{2}-\d{2}\/$/;
function validateUrl(value){
 if(typeof value!=='string'||(!URLS.has(value)&&!isPdf(value)&&!dayPage.test(value)))throw Error('url_rejected');
 return new URL(value);
}
async function collect(url,chromium){
 const target=validateUrl(url),pdf=isPdf(url),navigation=pdf?NSA_INDEX:url,began=Date.now();
 const browser=await chromium.launch({headless:true,timeout:10000,chromiumSandbox:process.platform==='linux'});
 const deadline=setTimeout(()=>browser.close().catch(()=>{}),Math.max(1,30000-(Date.now()-began)));
 let requests=0,documents=0,denied='';
 const official=dayPage.test(url);
 let requested=false,deliver;
 const raceData=new Promise(resolve=>{deliver=resolve});

 try{
  const context=await browser.newContext({serviceWorkers:'block',acceptDownloads:false,locale:'en-US'});
  await context.route('**/*',async route=>{
   const req=route.request();let u;try{u=new URL(req.url());}catch{return route.abort();}
   if(official){
    if(denied||Date.now()-began>30000||u.origin!==target.origin||u.username||u.password)return route.abort();
    const isDoc=req.resourceType()==='document'&&req.method()==='GET'&&u.href===url&&!req.frame().parentFrame();
    const script=req.resourceType()==='script'&&req.method()==='GET'&&u.pathname.startsWith('/_next/static/');
    // 仅接受公开结果页自己发起的同址 Next 数据加载，禁止其他 API 和跨站请求。
    const action=!requested&&req.method()==='POST'&&req.resourceType()==='fetch'&&u.href===url&&
      !req.frame().parentFrame()&&req.headers()['next-action'];
    if(!isDoc&&!script&&!action)return route.abort();
    if((isDoc&&++documents>1)||++requests>96){denied='request_limit';return route.abort()}
    if(action)requested=true;
    try{
     const response=await route.fetch({maxRedirects:0,timeout:16000});
     if(response.status()!==200)throw Error('upstream_'+response.status());
     if(action){
      if(!response.headers()['content-type']?.startsWith('text/x-component'))throw Error('invalid_content_type');
      const bytes=await response.body();
      if(bytes.length>MAX_BYTES)throw Error('response_limit');
      const text=bytes.toString('utf8');
      if(!['"entriesApi"','"trackApi"','"racesApi"'].every(k=>text.includes(k)))throw Error('invalid_result_page');
      deliver(text);
     }
     return await route.fulfill({response});
    }catch{denied='official_document_rejected';deliver(null);return route.abort()}
   }
   if(denied||Date.now()-began>30000||u.origin!==target.origin||!['GET','HEAD'].includes(req.method())||!['document','script','xhr','fetch'].includes(req.resourceType()))return route.abort();
   if(req.resourceType()==='document'&&(u.href!==navigation||req.frame().parentFrame()||++documents>1)){denied='navigation_rejected';return route.abort();}
   if(++requests>96){denied='request_limit';return route.abort();}
   return route.continue();
  });
  const page=await context.newPage();page.setDefaultTimeout(20000);
  const response=await page.goto(navigation,{waitUntil:'domcontentloaded'});
  if(response?.status()!==200||denied)throw Error(denied||'upstream_'+response?.status());
  if(page.url()!==navigation)throw Error('navigation_rejected');
  const title=await page.title();
  if(/access denied|captcha|sign in|just a moment|verify.*human|challenge/i.test(title))throw Error('login_or_challenge_required');
  if(official){
   let timer;
   const race_data=await Promise.race([raceData,new Promise(resolve=>{timer=setTimeout(()=>resolve(null),9000)})])
    .finally(()=>clearTimeout(timer));
   if(!race_data||denied||page.url()!==url||documents!==1)throw Error('official_document_rejected');
   return {url,final_url:url,race_data,navigation_count:documents,document_requests:2,
    resource_requests:requests,observed_at:new Date().toISOString(),elapsed_ms:Date.now()-began};
  }
  if(pdf){
   const data=await page.evaluate(async({url,max})=>{
    if(!Array.from(document.querySelectorAll('a[href]')).some(a=>a.href===url))throw Error('directory_link_missing');
    const response=await fetch(url,{credentials:'omit',redirect:'error'});
    if(response.status!==200)throw Error('upstream_'+response.status);
    if(response.url!==url||response.headers.get('content-type')?.split(';')[0].trim()!=='application/pdf')throw Error('pdf_response_rejected');
    if(Number(response.headers.get('content-length')||0)>max)throw Error('response_limit');
    const reader=response.body.getReader(),parts=[];let size=0;
    while(true){const {done,value}=await reader.read();if(done)break;size+=value.length;if(size>max){await reader.cancel();throw Error('response_limit');}parts.push(value);}
    const bytes=new Uint8Array(size);let offset=0;for(const part of parts){bytes.set(part,offset);offset+=part.length;}
    if(new TextDecoder().decode(bytes.slice(0,5))!=='%PDF-')throw Error('pdf_signature');
    let binary='';for(let i=0;i<bytes.length;i+=4096)binary+=String.fromCharCode(...bytes.subarray(i,i+4096));
    const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))).map(x=>x.toString(16).padStart(2,'0')).join('');
    return {bytes_b64:btoa(binary),raw_sha256:sha};
   },{url,max:MAX_PDF});
   if(denied||page.url()!==navigation||Date.now()-began>30000)throw Error(denied||'response_limit');
   return {url,final_url:url,directory_url:navigation,...data,navigation_count:documents,document_requests:2,
    resource_requests:requests,observed_at:new Date().toISOString(),elapsed_ms:Date.now()-began};
  }
  const html=await page.evaluate(()=>{
   const clone=document.documentElement.cloneNode(true);
   clone.querySelectorAll('script,style,link,iframe,noscript,svg,img,input,form').forEach(el=>el.remove());
   return '<!DOCTYPE html>'+clone.outerHTML;
  });
  if(denied)throw Error(denied);
  if(page.url()!==navigation)throw Error('navigation_rejected');
  if(Buffer.byteLength(html)>MAX_BYTES||Date.now()-began>30000)throw Error('response_limit');
  return {url,final_url:page.url(),html,navigation_count:documents,resource_requests:requests,
   observed_at:new Date().toISOString(),elapsed_ms:Date.now()-began};
 }finally{clearTimeout(deadline);await browser.close();}
}
module.exports={collect,validateUrl,MAX_BYTES,MAX_PDF};
