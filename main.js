(function(){
var $=function(i){return document.getElementById(i)},R=document.documentElement,rm=matchMedia('(prefers-reduced-motion:reduce)').matches;
var tb=$('theme');if(tb)tb.addEventListener('click',function(){var n=R.dataset.theme==='dark'?'light':'dark';R.dataset.theme=n;try{localStorage.setItem('sp-theme',n)}catch(e){}});
var rail=$('rail'),top=$('top'),sp=$('spacer'),chap=$('chap'),last=scrollY,t,ringing=0;
function H(){return innerHeight}
function spacer(){if(top&&sp&&!top.classList.contains('min'))sp.style.height=top.offsetHeight+'px'}
function upd(){var d=document.documentElement.scrollHeight-H(),p=d>0?Math.min(1,Math.max(0,scrollY/d)):0;
if(top){if(scrollY>90)top.classList.add('min');else if(scrollY<30)top.classList.remove('min')}
var v=scrollY-last;last=scrollY;
if(rail){rail.style.setProperty('--len',(12+p*(H()-72))+'px');
if(!rm){rail.style.setProperty('--a',Math.max(-16,Math.min(16,v*.9))+'deg');clearTimeout(t);t=setTimeout(function(){rail.style.setProperty('--a','0deg')},90)}
if(p>.995&&!ringing){ringing=1;rail.classList.add('ring');setTimeout(function(){rail.classList.remove('ring')},950)}if(p<.9)ringing=0}
if(chap){chap.style.opacity=scrollY>60?1:0;chap.textContent='Ch. '+(1+Math.round(p*127))}
var cur='';['how','sites','faq','about'].forEach(function(i){var e=$(i);if(e&&e.getBoundingClientRect().top<H()*.4)cur=i});if(d-scrollY<4)cur='about';
document.querySelectorAll('.menu a').forEach(function(a){var h=a.getAttribute('href')||'';a.classList.toggle('on',cur!==''&&h.slice(-(cur.length+1))==='#'+cur)})}
addEventListener('scroll',function(){requestAnimationFrame(upd)},{passive:true});
addEventListener('resize',function(){spacer();upd()});spacer();upd();
var p=document.querySelector('.ping');
if(p){var M=['<b>New chapters</b><br>Your Series \u2013 Ch. 128','<b>New chapters</b><br>Another Series \u2013 Ch. 51 \uD83D\uDD12 early access','<b>Asura Scans</b><br>Third Series \u2013 Ch. 103 \uD83D\uDD12 free in ~6h','<b>New chapters</b><br>Fourth Series \u2013 Ch. 27'],i=0;
function go(){p.innerHTML=M[i++%M.length];p.classList.add('in');setTimeout(function(){p.classList.remove('in')},2900)}
if(rm)p.classList.add('in');else{setTimeout(go,1300);setInterval(go,4200)}}
function dlg(id,close){var d=$(id);if(!d)return null;d.addEventListener('click',function(e){if(e.target===d)d.close()});(close||[]).forEach(function(b){var e=$(b);if(e)e.addEventListener('click',function(){d.close()})});return d}
var g=dlg('go',['no']);
if(g){var u='';document.querySelectorAll('.site').forEach(function(b){b.addEventListener('click',function(){u=b.dataset.url;$('goname').textContent=b.dataset.name;$('goimg').src=b.dataset.img;g.showModal()})});
$('yes').addEventListener('click',function(){window.open(u,'_blank','noopener');g.close()})}
var q=dlg('qr',['qrDone','qrGo']),qo=$('qrOpen');if(q&&qo)qo.addEventListener('click',function(){q.showModal()});
document.querySelectorAll('.menu a').forEach(function(a){a.addEventListener('click',function(e){var h=a.getAttribute('href')||'',i=h.indexOf('#');if(i<0)return;var el=$(h.slice(i+1));if(el){e.preventDefault();el.scrollIntoView({behavior:rm?'auto':'smooth'})}})});
})();
