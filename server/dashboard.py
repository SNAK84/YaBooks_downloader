"""Queue dashboard, with text-only rendering of untrusted job metadata."""
DASHBOARD = """<h2>Панель управления</h2><p>Пользователь: admin · <a href="/api/v1/health">Состояние API</a> · <button id="logout">Выйти</button></p>
<p><strong>Тестовая очередь:</strong> движок загрузки ещё не подключён. Задания сохраняются, но файлы не загружаются.</p>
<form id="add"><h3>Добавить книгу</h3>
<label for="url">Ссылка HTTPS (без параметров и токенов)</label><input id="url" type="url" required maxlength="2048" placeholder="https://…" style="width:95%">
<label for="title">Название (необязательно)</label><input id="title" maxlength="300" style="width:95%">
<label for="format">Формат</label><select id="format"><option value="epub">EPUB</option><option value="m4a">M4A — главы</option><option value="mp3">MP3 — главы</option><option value="m4b">M4B</option><option value="cbz">CBZ</option></select><div><button>Добавить в очередь</button></div></form>
<p id="msg" role="status"></p><hr><h3>Задания</h3><label for="filter">Фильтр</label><select id="filter"><option value="">Все</option><option value="queued">Ожидают</option><option value="paused">На паузе</option><option value="canceled">Отменённые</option></select>
<p id="count"></p><div id="jobs"></div><button id="prev">Назад</button> <button id="next">Далее</button>
<script>
const $=id=>document.getElementById(id);let offset=0;const limit=25;let loading=false;
const labels={queued:'Ожидает подключения движка',paused:'На паузе',canceled:'Отменено'};
async function api(path,body){const opts=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};const r=await fetch(path,opts);if(r.status===401){location.replace('/login');throw Error('Сессия завершена')}if(!r.ok)throw Error(r.status===409?'Задание уже существует или действие недоступно':r.status===422?'Проверьте введённые данные':'Ошибка HTTP '+r.status);return r.json()}
function report(e){$('msg').textContent=e.message||'Ошибка сервера'}
async function refresh(){if(loading)return;loading=true;try{const d=await api('/api/v1/downloads?limit='+limit+'&offset='+offset+($('filter').value?'&status='+$('filter').value:''));if(offset>=d.total&&offset>0){offset=Math.max(0,offset-limit);loading=false;return refresh()}$('count').textContent='Всего: '+d.total;$('prev').disabled=offset===0;$('next').disabled=offset+limit>=d.total;$('jobs').replaceChildren();
for(const j of d.items){const box=document.createElement('section');box.style.margin='10px 0';const h=document.createElement('strong');h.textContent=j.title||j.source_url;box.append(h);const p=document.createElement('p');p.textContent=j.format.toUpperCase()+' · '+labels[j.status];box.append(p);if(j.title){const u=document.createElement('small');u.textContent=j.source_url;u.style.overflowWrap='anywhere';box.append(u,document.createElement('br'))}
for(const [action,label] of (j.status==='queued'?[['pause','Пауза'],['cancel','Отменить']]:j.status==='paused'?[['resume','Продолжить'],['cancel','Отменить']]:[])){const b=document.createElement('button');b.textContent=label;b.onclick=async()=>{b.disabled=true;try{await api('/api/v1/downloads/'+j.id+'/'+action,{});$('msg').textContent='Состояние изменено';await refresh()}catch(e){report(e)}finally{b.disabled=false}};box.append(b,document.createTextNode(' '))}$('jobs').append(box)}
}catch(e){report(e)}finally{loading=false}}
$('add').onsubmit=async e=>{e.preventDefault();const b=e.target.querySelector('button');b.disabled=true;try{await api('/api/v1/downloads',{source_url:$('url').value,title:$('title').value,format:$('format').value});$('url').value='';$('title').value='';$('filter').value='';offset=0;$('msg').textContent='Задание добавлено';await refresh()}catch(e){report(e)}finally{b.disabled=false}};
$('filter').onchange=()=>{offset=0;refresh()};$('prev').onclick=()=>{offset=Math.max(0,offset-limit);refresh()};$('next').onclick=()=>{offset+=limit;refresh()};$('logout').onclick=async()=>{try{await api('/api/v1/auth/logout',{});location.replace('/login')}catch(e){report(e)}};refresh();
</script>"""
