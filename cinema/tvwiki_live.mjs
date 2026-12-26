// BRO CINEMA: public index/episode metadata only, never streaming media.
// Browser users cannot supply an upstream URL, host or arbitrary path.
// All outbound connections must match a trusted TVWiki numbered hostname.
const HOST_RE = /^tvwiki[1-9][0-9]{0,2}\.(?:net|site)$/;
const ROUTES = new Set(["movie","kor_movie","drama","ent"]);
const TLT_MS = 15 * 60 * 1000;
const EP_TTL_MS = 10 * 60 * 1000;
const MAX_HTML_BYTES = 1_200_000;
const hostCache={value:"",until:0};
let listingCache={value:null,until:0,pending:null};
const episodeCache=new Map();

function pathParts(url,route) {
  try{
    const u=new URL(url);
    if(u.protocol!=="https:"||!HOST_RE.test(u.hostname)||u.username||u.password||u.port) return null;
    const m=/^\/(movie|kor_movie|drama|ent)\/(\d+)(?:\/(\d+))?$/.exec(u.pathname);
    if(!m||(route&&m[1]!==route)) return null;
    return {host:u.hostname,route:m[1],work:m[2],episode:m[3]||""};
  }catch{return null}
}
function decodeHTML(value){
  return String(value||"").replace(/<[^>]*>/g," ")
    .replace(/&(?:amp|lt|gt|quot|apos|nbsp);|&#(?:x[0-9a-fA-F]+|\d+);/gi,x=>{
      const v=x.toLowerCase();
      const simple={"&amp;":"&","&lt;":"<","&gt;":">","&quot;":'"',"&apos;":"'","&nbsp;":" "};
      if(simple[v])return simple[v];
      const hex=v.startsWith("&#x");
      const num=parseInt(v.slice(hex?3:2,-1),hex?16:10);
      return Number.isInteger(num)&&num>0&&num<=0x10ffff?String.fromCodePoint(num):"";
    }).replace(/\s+/g," ").trim();
}
function listSection(html){
  const m=/<div\s+id=["']list_type["'][^>]*>([\s\S]*?)<\/ul>/i.exec(html);
  return m?m[1]:"";
}
function extractTitleHosts(html,route){
  const text=listSection(html);
  const list=[];
  const rex=/<a\b[^>]*href=["']([^"']+)["'][^>]*class=["'][^"']*\btitle2\b[^"']*["'][^>]*>/gi;
  for(const match of text.matchAll(rex)){
    const u=pathParts(decodeHTML(match[1]),route);
    if(u)list.push(u.host);
  }
  return list;
}
function dominantHost(html,route){
  const hosts=extractTitleHosts(html,route);
  if(hosts.length<10)return "";
  const counts=new Map();
  for(const host of hosts)counts.set(host,(counts.get(host)||0)+1);
  const winner=[...counts].sort((a,b)=>b[1]-a[1])[0];
  return winner[1]>=10 && winner[1]/hosts.length>=.8?winner[0]:"";
}
async function boundedFetch(url,timeoutMs=15000){
  let next=new URL(url);
  for(let redirects=0;redirects<4;redirects++){
    if(next.protocol!=="https:"||!HOST_RE.test(next.hostname)||next.username||next.password||next.port)
      throw Error("Public metadata hostname not allowed");
    const r=await fetch(next.href,{redirect:"manual",signal:AbortSignal.timeout(timeoutMs),headers:{
      "Accept":"text/html,application/xhtml+xml",
      "User-Agent":"BRO-CINEMA-PublicMetadata/2.0"
    }});
    if([301,302,303,307,308].includes(r.status)){
      const location=r.headers.get("location");
      if(!location)throw Error("Missing source redirect location");
      next=new URL(location,next);
      continue;
    }
    if(!r.ok)throw Error("TVWiki public metadata HTTP "+r.status);
    const len=Number(r.headers.get("content-length")||0);
    if(len>MAX_HTML_BYTES)throw Error("TVWiki metadata too large");
    const chunks=[];
    let n=0;
    if(!r.body)throw Error("Empty metadata response");
    for await (const chunk of r.body){
      n+=chunk.length;
      if(n>MAX_HTML_BYTES)throw Error("TVWiki metadata size limit");
      chunks.push(chunk);
    }
    return {html:Buffer.concat(chunks.map(c=>Buffer.from(c))).toString("utf8"),host:next.hostname};
  }
  throw Error("Too many metadata redirects");
}
function hostProbeCandidates(preferred){
  const seen=new Set(),ordered=[];
  function add(host){
    if(HOST_RE.test(host||"")&&!seen.has(host)){seen.add(host);ordered.push(host)}
  }
  // Keep a known live .site index as a safe discovery starting point, but
  // independently verify it and reject it if the source has moved again.
  for(const host of [preferred,hostCache.value,"tvwiki27.site","tvwiki61.net","tvwiki60.net"])add(host);
  for(const suffix of ["site","net"]){
    const numbers=ordered.map(host=>new RegExp("^tvwiki(\\d+)\\."+suffix+"$").exec(host))
      .filter(Boolean).map(match=>Number(match[1]));
    if(!numbers.length)continue;
    const latest=Math.max(...numbers);
    for(let n=latest+1;n<=Math.min(999,latest+24);n++)add("tvwiki"+n+"."+suffix);
  }
  return ordered;
}
async function verifyHost(probeHost){
  const probe=await boundedFetch("https://"+probeHost+"/movie?sst=subidx&page=1",6000);
  const found=dominantHost(probe.html,"movie");
  if(!found)throw Error("Unverifiable movie index host");
  const verified=await boundedFetch("https://"+found+"/movie?sst=subidx&page=1",9000);
  if(verified.host!==found||dominantHost(verified.html,"movie")!==found)
    throw Error("Live public title index did not verify host");
  return found;
}
async function currentHost(preferred){
  if(hostCache.value&&Date.now()<hostCache.until)return hostCache.value;
  const candidates=hostProbeCandidates(preferred);
  const seedCount=Math.min(candidates.length,new Set([preferred,hostCache.value,"tvwiki27.site","tvwiki61.net","tvwiki60.net"].filter(x=>HOST_RE.test(x||""))).size);
  // Previously confirmed sources are checked first, before any look-ahead.
  for(const candidate of candidates.slice(0,seedCount)){
    try{
      const found=await verifyHost(candidate);
      hostCache.value=found;hostCache.until=Date.now()+TLT_MS;
      return found;
    }catch(error){
      if(/HTTP 40[13]|HTTP 429/.test(String(error)))throw Error("Source refused public metadata request");
    }
  }
  // If older domains have disappeared, inspect a bounded set of candidate
  // successors. Verify public list links before switching, never guess URLs.
  for(let i=seedCount;i<candidates.length;i+=4){
    const chunk=candidates.slice(i,i+4);
    const results=await Promise.allSettled(chunk.map(verifyHost));
    for(const result of results){
      if(result.status==="fulfilled"){
        hostCache.value=result.value;hostCache.until=Date.now()+TLT_MS;
        return result.value;
      }
      if(/HTTP 40[13]|HTTP 429/.test(String(result.reason)))
        throw Error("Source refused public metadata request");
    }
  }
  throw Error("Current TVWiki hostname could not be verified; preserving prior catalog");
}

function indexItems(html,route,host){
  const section=listSection(html),items=[],seen=new Set();
  const rex=/<div\s+class=["']box["'][^>]*>([\s\S]*?)<\/div>/gi;
  for(const m of section.matchAll(rex)){
    const anchor=/<a\s+href=["']([^"']+)["']\s+class=["']title2["'][^>]*>([\s\S]*?)<\/a>/i.exec(m[1]);
    if(!anchor)continue;
    const parsed=pathParts(decodeHTML(anchor[1]),route);
    if(!parsed||parsed.host!==host||seen.has(parsed.work))continue;
    const title=decodeHTML(anchor[2]);
    if(!title||title.length>180)continue;
    seen.add(parsed.work);
    const p=/<img\s+src=["']([^"']+)["']/i.exec(m[1]);
    let poster="";
    if(p){
      try{
        const u=new URL(decodeHTML(p[1]));
        if(u.protocol==="https:"&&(u.hostname==="image.tmdb.org"||HOST_RE.test(u.hostname))&&!u.pathname.endsWith("/no3.png")){
          if(HOST_RE.test(u.hostname))u.hostname=host;
          poster=u.href;
        }
      }catch{}
    }
    const category={movie:"영화",kor_movie:"한국영화",drama:"드라마",ent:"예능"}[route];
    items.push({id:"tvwiki-"+(route==="kor_movie"?"kr":route)+"-"+parsed.work,
      category,title,tvwikiPage:"https://"+host+"/"+route+"/"+parsed.work+(parsed.episode?"/"+parsed.episode:""),
      tvwikiRank:items.length,tvwikiPageStatus:parsed.episode?"episode":"listing",
      sourceProvider:"TVWiki public latest broadcast index",poster});
  }
  return items;
}
function episodeItems(html,route,work,host){
  const m=/<div\s+id=["']other_list["'][^>]*>[\s\S]*?<ul[^>]*>([\s\S]*?)<\/ul>/i.exec(html);
  if(!m)throw Error("No public episode list in TVWiki detail");
  const episodes=new Map();
  const anchors=/<a\b[^>]*href=["']([^"']+)["'][^>]*class=["'][^"']*\btitle\b[^"']*\bep-link\b[^"']*["'][^>]*>([\s\S]*?)<\/a>/gi;
  for(const a of m[1].matchAll(anchors)){
    const parsed=pathParts(decodeHTML(a[1]),route);
    if(!parsed||parsed.work!==work||parsed.host!==host||!parsed.episode)continue;
    const label=decodeHTML(a[2]);
    const num=/(?<!\d)(\d{1,4})\s*(?:화|회)(?!\d)/.exec(label);
    if(!num)continue;
    const n=Number(num[1]);
    if(n<1||n>9999)continue;
    episodes.set(n,{number:n,label:n+"화",pageUrl:"https://"+host+"/"+route+"/"+work+"/"+parsed.episode});
  }
  return [...episodes.values()].sort((a,b)=>a.number-b.number).slice(-400);
}
export async function latestTitles(preferred){
  const now=Date.now();
  if(listingCache.value&&now<listingCache.until)return listingCache.value;
  if(listingCache.pending)return listingCache.pending;
  listingCache.pending=(async()=>{
    const host=await currentHost(preferred);
    const routes=["movie","kor_movie","drama","ent"];
    const results=await Promise.allSettled(routes.map(async route=>{
      const data=await boundedFetch("https://"+host+"/"+route+"?sst=subidx&page=1");
      if(data.host!==host||dominantHost(data.html,route)!==host)throw Error("Source index host mismatch");
      const items=indexItems(data.html,route,host);
      if(items.length<10)throw Error("Insufficient public title entries");
      return items;
    }));
    const items=[],statuses={};
    for(let i=0;i<routes.length;i++){
      const r=results[i];
      if(r.status==="fulfilled"){statuses[routes[i]]="ok";items.push(...r.value)}
      else statuses[routes[i]]="unavailable";
    }
    if(items.length<10)throw Error("All public title indexes unavailable");
    const payload={status:Object.values(statuses).every(x=>x==="ok")?"ok":"partial",
      checkedAt:new Date().toISOString(),host,items,categories:statuses};
    listingCache={value:payload,until:Date.now()+TLT_MS,pending:null};
    return payload;
  })().finally(()=>{listingCache.pending=null});
  return listingCache.pending;
}
export async function latestEpisodes(route,work,preferred,detailEpisode=""){
  if(!["drama","ent"].includes(route)||!/^\d{1,12}$/.test(String(work)))throw Error("Invalid public episode lookup");
  const key=route+":"+work+":"+detailEpisode;
  const prev=episodeCache.get(key),now=Date.now();
  if(prev&&now<prev.until)return prev.value;
  const host=await currentHost(preferred);
  if(detailEpisode && !/^\d{1,12}$/.test(String(detailEpisode)))throw Error("Invalid episode identifier");
  const data=await boundedFetch("https://"+host+"/"+route+"/"+work+(detailEpisode?"/"+detailEpisode:""));
  if(data.host!==host)throw Error("Episode source host mismatch");
  const episodes=episodeItems(data.html,route,String(work),host);
  const value={host,checkedAt:new Date().toISOString(),route,work,episodes};
  if(episodeCache.size>300)episodeCache.clear();
  episodeCache.set(key,{value,until:Date.now()+EP_TTL_MS});
  return value;
}
export const tvwikiSourceTesting={pathParts,dominantHost,indexItems,episodeItems,decodeHTML,hostProbeCandidates};
