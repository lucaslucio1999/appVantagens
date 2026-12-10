const CACHE='vantagem-static-v10';
const ASSETS=['./style.css','./app.js','./manifest.webmanifest','./icon.svg'];
self.addEventListener('install',event=>event.waitUntil(caches.open(CACHE).then(cache=>cache.addAll(ASSETS).then(()=>self.skipWaiting()))));
self.addEventListener('activate',event=>event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(key=>key.startsWith('vantagem-static-')&&key!==CACHE).map(key=>caches.delete(key)))).then(()=>self.clients.claim())));
self.addEventListener('fetch',event=>{
  if(event.request.method!=='GET')return;
  const url=new URL(event.request.url);
  if(url.pathname==='/'||url.pathname==='/index.html'||url.pathname==='/historico'||url.pathname==='/analises'||url.pathname.startsWith('/api/')||url.pathname.startsWith('/admin')||url.pathname==='/login'||url.pathname==='/cadastro'||url.pathname==='/conta'||url.pathname==='/sair'){
    event.respondWith(fetch(event.request,{cache:'no-store'}));
    return;
  }
  event.respondWith(caches.match(event.request).then(cached=>cached||fetch(event.request).then(response=>{
    const copy=response.clone();
    caches.open(CACHE).then(cache=>cache.put(event.request,copy));
    return response;
  }).catch(()=>caches.match('./index.html'))));
});
self.addEventListener('notificationclick',event=>{event.notification.close();event.waitUntil(clients.openWindow('./#ofertas'))});
self.addEventListener('push',event=>{let data={title:'Vantagem: novas ofertas',body:'Há novidades nas ofertas da sua região.'};try{data={...data,...event.data.json()}}catch{}event.waitUntil(self.registration.showNotification(data.title,{body:data.body,icon:'icon.svg',badge:'icon.svg',data:{url:'/#ofertas'}}))});
