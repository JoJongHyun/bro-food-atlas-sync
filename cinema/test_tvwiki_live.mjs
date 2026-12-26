import test from 'node:test';
import assert from 'node:assert/strict';
import {tvwikiSourceTesting as s} from './tvwiki_live.mjs';

function listing(host,route='movie'){
  return '<div id="list_type"><ul>'+
    Array.from({length:30},(_,i)=>'<li><div class="box">'+
      '<a href="https://'+host+'/'+route+'/'+(34500+i)+'/'+(406790000+i)+'" class="title2">작품 '+i+'</a>'+
      '<img src="https://image.tmdb.org/t/p/w500/p'+i+'.jpg"></div></li>').join('')+
    '</ul></div>';
}
test('live index uses only validated current TVWiki hostname',()=>{
  assert.equal(s.dominantHost(listing('tvwiki70.net'),'movie'),'tvwiki70.net');
  assert.equal(s.dominantHost(listing('tvwiki27.site'),'movie'),'tvwiki27.site');
  assert.equal(s.pathParts('https://tvwiki27.site/drama/123/456','drama').host,'tvwiki27.site');
  assert.ok(s.hostProbeCandidates('tvwiki27.site').includes('tvwiki28.site'));
  assert.ok(s.hostProbeCandidates('tvwiki61.net').includes('tvwiki70.net'));
  assert.ok(s.hostProbeCandidates('tvwiki70.net').includes('tvwiki71.net'));
  assert.ok(!s.hostProbeCandidates('untrusted.example').includes('untrusted.example'));
  assert.equal(s.dominantHost(listing('untrusted.example'),'movie'),'');
  assert.equal(s.pathParts('https://tvwiki70.net/movie/123/456','movie').work,'123');
  assert.equal(s.pathParts('http://tvwiki70.net/movie/123/456','movie'),null);
  assert.equal(s.pathParts('https://tvwiki70.net.evil.example/movie/123/456','movie'),null);
  const movies=s.indexItems(listing('tvwiki70.net'),'movie','tvwiki70.net');
  assert.equal(movies.length,30);
  assert.equal(movies[0].id,'tvwiki-movie-34500');
  assert.equal(movies[0].tvwikiPage,'https://tvwiki70.net/movie/34500/406790000');
  assert.equal(s.indexItems(listing('tvwiki61.net'),'movie','tvwiki70.net').length,0);
  const dramas=s.indexItems(listing('tvwiki70.net','drama'),'drama','tvwiki70.net');
  assert.equal(dramas[0].category,'드라마');
});
test('live episodes are real listed links only and numerically ordered',()=>{
  const detail='<div id="other_list"><ul>'+
    '<li><a href="https://tvwiki70.net/drama/12802/406799903" class="title on ep-link">신의 구슬 13화</a></li>'+
    '<li><a href="https://tvwiki70.net/drama/12802/406799902" class="title on ep-link">신의 구슬 12화</a></li>'+
    '<li><a href="https://tvwiki70.net/drama/12803/406799901" class="title on ep-link">다른 작품 11화</a></li>'+
    '<li><a href="https://bad.example/drama/12802/406799900" class="title on ep-link">가짜 14화</a></li>'+
    '</ul></div>';
  const episodes=s.episodeItems(detail,'drama','12802','tvwiki70.net');
  assert.deepEqual(episodes.map(x=>x.number),[12,13]);
  assert.equal(episodes[1].pageUrl,'https://tvwiki70.net/drama/12802/406799903');
  assert.deepEqual(s.episodeItems(detail,'ent','12802','tvwiki70.net'),[]);
});
