document.querySelectorAll('.pw .pwb').forEach(function(b){b.addEventListener('click',function(){
var i=b.parentNode.querySelector('input'),s=i.type==='password';i.type=s?'text':'password';
b.textContent=s?'Hide':'Show';b.setAttribute('aria-pressed',s)})});
var dds=document.querySelectorAll('details.dd');
dds.forEach(function(d){d.addEventListener('toggle',function(){if(d.open)dds.forEach(function(o){if(o!==d)o.open=false})})});
document.addEventListener('click',function(e){dds.forEach(function(d){if(d.open&&!d.contains(e.target))d.open=false})});
document.addEventListener('keydown',function(e){if(e.key==='Escape')dds.forEach(function(d){if(d.open){d.open=false;d.querySelector('summary').focus()}})});
document.querySelectorAll('[data-copy]').forEach(function(b){b.addEventListener('click',function(){
var t=b.getAttribute('data-copy'),done=function(){b.textContent='Copied!';setTimeout(function(){b.textContent='Copy'},1800)};
if(navigator.clipboard)navigator.clipboard.writeText(t).then(done);})});
var pf=document.getElementById('photo-file');
if(pf)pf.addEventListener('change',function(){var f=pf.files[0],msg=document.getElementById('photo-msg');if(!f)return;
if(!window.createImageBitmap){msg.textContent='Your browser cannot resize photos. Try another browser.';return}
createImageBitmap(f).then(function(img){var s=Math.min(img.width,img.height),c=document.getElementById('photo-canvas'),x=c.getContext('2d');
c.width=c.height=256;x.drawImage(img,(img.width-s)/2,(img.height-s)/2,s,s,0,0,256,256);
var q=.88,d;do{d=c.toDataURL('image/jpeg',q);q-=.12}while(d.length>58000&&q>.3);
document.getElementById('photo-data').value=d.split(',')[1];c.hidden=false;document.getElementById('photo-cur').hidden=true;
document.getElementById('photo-save').disabled=false;msg.textContent='Looks good? Press Save picture.'})
.catch(function(){msg.textContent='We could not read that file. Choose a JPG or PNG photo.'})});
document.querySelectorAll('.court-photo').forEach(function(inp){inp.addEventListener('change',function(){
var f=inp.files[0],msg=document.getElementById('court-photo-msg');if(!f)return;
if(!window.createImageBitmap){msg.textContent='Your browser cannot resize photos. Try another browser.';return}
msg.textContent='Uploading...';
createImageBitmap(f).then(function(img){var c=document.createElement('canvas'),x=c.getContext('2d'),max=1280,q=.85,d;
do{var k=Math.min(1,max/Math.max(img.width,img.height));c.width=Math.round(img.width*k);c.height=Math.round(img.height*k);
x.fillStyle='#fff';x.fillRect(0,0,c.width,c.height);x.drawImage(img,0,0,c.width,c.height);
d=c.toDataURL('image/jpeg',q);max*=.85;q=Math.max(.5,q-.07)}while(d.length>300000);
var form=inp.closest('form');form.elements.photo.value=d.split(',')[1];form.submit()})
.catch(function(){msg.textContent='We could not read that file. Choose a JPG or PNG photo.'})})});
document.querySelectorAll('[data-geo]').forEach(function(b){b.addEventListener('click',function(){
var out=document.getElementById('geo-msg'),fill=b.getAttribute('data-geo')==='fill';
if(!navigator.geolocation){out.textContent='Your browser cannot share its location.';return}
b.disabled=true;out.textContent='Finding your location...';
navigator.geolocation.getCurrentPosition(function(p){var c=p.coords;
if(fill){document.getElementById('lat').value=c.latitude.toFixed(6);document.getElementById('lng').value=c.longitude.toFixed(6);
out.textContent='Filled in. Press Save location.';b.disabled=false;return}
var u=new URL(location.href);u.searchParams.set('lat',c.latitude.toFixed(3));u.searchParams.set('lng',c.longitude.toFixed(3));
location.href=u.pathname+u.search+(b.getAttribute('data-hash')||'#near')},
function(e){b.disabled=false;out.textContent=e.code===1?'Location access was blocked. Allow it in your browser settings, or search by barangay instead.':'We could not find your location. Try again, or search by barangay instead.'},
{enableHighAccuracy:true,timeout:12000,maximumAge:60000})})});
