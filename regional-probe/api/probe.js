const robotsParser = require('robots-parser');
const cheerio = require('cheerio');
const { createHash } = require('node:crypto');
const UA = 'editais-bot/1.0';
const LIMIT = 1024 * 1024;
const year = new Intl.DateTimeFormat('en-US',{year:'numeric',timeZone:'America/Sao_Paulo'}).format(new Date());
const targets = [
  { name: 'FAPERN', url: 'https://www.fapern.rn.gov.br/documentos/Editais/Editais%20' + year + '/' },
  { name: 'FAPESQ', url: 'https://fapesq.rpp.br/noticias/editais-com-prazo-de-submissao-de-propostas-aberto' }
];
async function get(url, limit) {
  const start = Date.now();
  try {
    const r = await fetch(url, { method: 'GET', redirect: 'manual', cache: 'no-store', headers: {
      'User-Agent': UA, 'Accept': 'text/html,text/plain;q=0.9,*/*;q=0.1'
    }, signal: AbortSignal.timeout(12000) });
    const result = { http: r.status, milliseconds: Date.now()-start, type: r.headers.get('content-type') || '' };
    if (r.status >= 300 && r.status < 400) {
      result.redirect = r.headers.get('location') || '';
      await r.body?.cancel();
      return result;
    }
    if (r.status !== 200) { await r.body?.cancel(); return result; }
    if (Number(r.headers.get('content-length') || 0) > limit) {
      await r.body?.cancel(); return {...result, error:'response_too_large'};
    }
    const chunks=[]; let size=0;
    const reader=r.body.getReader();
    try {
      while (true) {
        const {value,done}=await reader.read();
        if (done) break;
        size+=value.byteLength;
        if (size>limit) { await reader.cancel(); return {...result,error:'response_too_large'}; }
        chunks.push(Buffer.from(value));
      }
    } finally { reader.releaseLock(); }
    const buffer=Buffer.concat(chunks);
    return {...result, bytes:size, milliseconds:Date.now()-start, sha256:createHash('sha256').update(buffer).digest('hex'), body:buffer.toString('utf8')};
  } catch (err) {
    return {error: err.name, code:err.cause?.code || err.code || null, milliseconds:Date.now()-start};
  }
}
function publicResult(r) { const {body,...meta}=r; return meta; }
function expected(name, html, base) {
  const $=cheerio.load(html), seen=new Set(), candidates=[];
  function add(anchor, title, base, prefix) {
    let link;try{link=new URL($(anchor).attr('href'),base)}catch{return;}
    if(link.protocol!=='https:'||link.origin!==new URL(base).origin||link.username||link.password||!link.pathname.startsWith(prefix)||link.pathname===prefix||link.search) return;
    link.hash='';
    if(seen.has(link.href))return;seen.add(link.href);
    candidates.push({titulo:String(title||'').replace(/\s+/g,' ').trim().slice(0,350),link:link.href,estado:'pendente_revalidacao',data_expiracao:null});
  }
  if(name==='FAPERN'){
    $('a[title][href]').each((_,e)=>{const t=$(e).attr('title');if(/^Edital\s+\d+/i.test(t||''))add(e,t,base,new URL(base).pathname);});
    const directory_marker=/documentos\/Editais\//i.test(html);
    return {directory_marker,candidate_folder_links:candidates.length,structure_ok:directory_marker&&candidates.length>0,candidates};
  }
  const root=$('#content-core [property="rnews:articleBody"]');
  root.find('a[href]').each((_,e)=>add(e,$(e).text(),base,'/editais/'));
  return {article_marker:root.length>0,candidate_document_links:candidates.length,structure_ok:root.length>0&&candidates.length>0,candidates};
}
async function probe(target) {
  const robotsUrl=new URL('/robots.txt',target.url).href;
  const robots=await get(robotsUrl,512000);
  const result={source:target.name,url:target.url,robots:publicResult(robots)};
  // Do not follow redirects or work around access restrictions. Missing robots
  // (404/410) is treated as no published robots rules; uncertainty stops the pilot.
  if (robots.error || ![200,404,410].includes(robots.http)) {
    return {...result,outcome:'policy_or_access_unconfirmed'};
  }
  if (robots.http===200) {
    if (!robots.type.toLowerCase().includes('text/plain') || /<html|<!doctype/i.test(robots.body||'')) {
      return {...result,outcome:'robots_format_unconfirmed'};
    }
    const p=robotsParser(robotsUrl,robots.body||'');
    if (p.isAllowed(target.url,UA)!==true) return {...result,outcome:'robots_disallowed'};
    const delay=Number(p.getCrawlDelay(UA)||0);
    if (!Number.isFinite(delay)||delay<0||delay>5) return {...result,outcome:'crawl_delay_exceeds_pilot'};
    if(delay>0) await new Promise(resolve=>setTimeout(resolve,delay*1000));
  }
  const page=await get(target.url,LIMIT);
  result.page=publicResult(page);
  if (page.error || page.http!==200) return {...result,outcome:'source_access_failed'};
  const evidence=expected(target.name,page.body||'',target.url);
  return {...result,evidence,outcome:evidence.structure_ok?'public_structure_observed':'structure_unconfirmed'};
}
module.exports=async (req,res)=>{
  res.setHeader('Cache-Control','no-store');
  if(req.method!=='GET') return res.status(405).json({error:'GET only'});
  if(Object.keys(req.query||{}).length) return res.status(400).json({error:'no input accepted'});
  const region=process.env.VERCEL_REGION||null;
  if(region!=='gru1') return res.status(503).json({region,outcome:'unexpected_region_no_requests'});
  const results=await Promise.all(targets.map(probe));
  const data={captured_at:new Date().toISOString(),region,user_agent:UA,mode:'read_only_connectivity_and_candidate_inventory',results,editorial_validation:false};
  console.log(JSON.stringify({...data,results:results.map(({evidence,...rest})=>({...rest,evidence:evidence?{...evidence,candidates:undefined}:undefined}))}));
  return res.status(200).json(data);
};