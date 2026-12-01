"""Administrator-only management of local access accounts."""
from server.layout import workspace_start
from server.auth import PASSWORD_MIN, PASSWORD_MAX, PASSWORD_SPECIAL
from html import escape
import json

USERS_ADMIN = workspace_start("users") + """<main class="userspage">
<section><h3>Создать пользователя</h3><p class="muted">У всех аккаунтов общие очередь, файлы, источники и настройки. Только администратор управляет пользователями.</p>
<form id="usercreate"><div class="fieldgrid"><label>Логин<input id="username" required maxlength="64" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="Например, reader"></label><div id="createpassword"></div></div><div class="submitrow"><button id="createbutton" class="primary" type="submit" disabled>Создать пользователя</button></div></form></section>
<p id="msg" role="status" aria-live="polite"></p>
<section><div class="jobtools"><h3>Аккаунты</h3><button id="reloadusers" type="button">Обновить</button></div><div id="users"></div></section>
</main></div></div>
<script>
const $=id=>document.getElementById(id);
const passwordPolicy=""" + json.dumps({"min": PASSWORD_MIN, "max": PASSWORD_MAX, "special": PASSWORD_SPECIAL}, ensure_ascii=False) + """;
const labels={invalid_username:'Логин: латинские буквы, цифры, точка, дефис или подчёркивание.',username_exists:'Логин уже занят.',invalid_password:'Пароль не соответствует требованиям.',user_not_found:'Пользователь не найден.',invalid_fields:'Проверьте поля формы.'};
function report(message){$('msg').textContent=message}
async function api(path,body){const r=await fetch(path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});if(r.status===401){location.replace('/login');throw Error('Сессия завершена')}let d;try{d=await r.json()}catch{throw Error('Сервер недоступен (HTTP '+r.status+')')}if(!r.ok)throw Error(labels[d.detail]||(r.status===403?'Недостаточно прав':r.status===503?'База данных временно занята':'Ошибка HTTP '+r.status));return d}
function el(tag,cls,txt){const node=document.createElement(tag);if(cls)node.className=cls;if(txt!==undefined)node.textContent=txt;return node}
function button(label,cls){const b=el('button',cls,label);b.type='button';return b}
function passwordChecks(value){const n=Array.from(value).length;return [n>=passwordPolicy.min&&n<=passwordPolicy.max,/[A-Z]/.test(value),/[a-z]/.test(value),/[0-9]/.test(value),Array.from(value).some(c=>passwordPolicy.special.includes(c))]}
let passwordId=0;
function passwordField(parent,caption,onChange){
 const id='user-password-'+(++passwordId),label=el('label','',caption);label.htmlFor=id;
 const row=el('div','passwordrow'),input=el('input');input.id=id;input.type='password';input.autocomplete='new-password';input.required=true;input.minLength=passwordPolicy.min;input.maxLength=passwordPolicy.max;input.setAttribute('aria-describedby',id+'-rules');input.autocapitalize='none';input.spellcheck=false;
 const toggle=button('Показать','passwordtoggle');toggle.setAttribute('aria-controls',id);toggle.setAttribute('aria-pressed','false');
 toggle.onclick=()=>{const show=input.type==='password';input.type=show?'text':'password';toggle.textContent=show?'Скрыть':'Показать';toggle.setAttribute('aria-pressed',String(show))};
 row.append(input,toggle);const rules=el('ul','passwordrules');rules.id=id+'-rules';
 const texts=['От '+passwordPolicy.min+' до '+passwordPolicy.max+' символов','Заглавная буква (A–Z)','Строчная буква (a–z)','Цифра (0–9)','Спецсимвол из '+passwordPolicy.special];
 const items=texts.map(text=>{const li=el('li');const mark=el('span','rulemark','○');mark.setAttribute('aria-hidden','true');const state=el('span','sr-only','Не выполнено: ');li.append(mark,state,document.createTextNode(text));rules.append(li);return {li,mark,state}});
 parent.append(label,row,rules);
 function update(){const checks=passwordChecks(input.value);checks.forEach((ok,i)=>{items[i].li.dataset.ok=String(ok);items[i].mark.textContent=ok?'✓':'○';items[i].state.textContent=ok?'Выполнено: ':'Не выполнено: '});const valid=checks.every(Boolean);onChange(valid);return valid}
 input.addEventListener('input',update);update();return {input,update,clear(){input.value='';input.type='password';toggle.textContent='Показать';toggle.setAttribute('aria-pressed','false');update()}};
}
const createButton=$('createbutton');const createdPassword=passwordField($('createpassword'),'Пароль',ok=>{createButton.disabled=!ok});
let busy=false;
function setBusy(value){busy=value;$('reloadusers').disabled=value;createButton.disabled=value||!passwordChecks(createdPassword.input.value).every(Boolean)}
function userCard(u){const card=el('article','usercard'),head=el('div','userhead'),title=el('div','username');title.append(el('strong','',u.username),el('small','muted',u.role==='admin'?'Администратор':'Пользователь'));const state=el('span','status',u.blocked?'Заблокирован':'Активен');state.dataset.state=u.blocked?'failed':'completed';head.append(title,state);card.append(head);
 if(u.role==='admin'){card.append(el('p','muted','Защищённый аккаунт. Смена пароля — через терминал сервера.'));return card}
 const details=el('details','advanced'),summary=el('summary','','Сменить пароль');details.append(summary);const form=el('form','userpasswordform'),save=button('Сохранить пароль','primary');save.type='submit';save.disabled=true;const pw=passwordField(form,'Новый пароль',ok=>save.disabled=!ok||busy);form.append(save);details.append(form);card.append(details);
 async function change(action,body){if(busy)return;setBusy(true);try{await api('/api/v1/users/'+encodeURIComponent(u.id)+'/'+action,body);report('Изменения сохранены.');await load()}catch(e){report(e.message)}finally{setBusy(false);pw.update()}}
 form.onsubmit=async e=>{e.preventDefault();if(!pw.update()||busy)return;const value=pw.input.value;pw.clear();await change('password',{password:value})};
 const actions=el('div','useractions');for(const [action,label] of [[u.blocked?'unblock':'block',u.blocked?'Разблокировать':'Заблокировать'],['revoke','Завершить сеансы'],['delete','Удалить аккаунт']]){const b=button(label,action==='delete'?'danger':'');b.onclick=async()=>{if(busy||!confirm(label+'? Общие загрузки и файлы останутся.'))return;await change(action,action==='delete'?{confirm:true}:{})};actions.append(b)}card.append(actions);return card
}
async function load(){const d=await api('/api/v1/users');const list=$('users');list.replaceChildren(userCard({username:'admin',role:'admin',blocked:false}),...d.items.map(userCard));if(!d.items.length)list.append(el('p','muted','Дополнительных пользователей пока нет.'))}
$('usercreate').onsubmit=async e=>{e.preventDefault();if(busy||!createdPassword.update())return;const body={username:$('username').value,password:createdPassword.input.value};createdPassword.clear();setBusy(true);try{await api('/api/v1/users',body);$('username').value='';report('Пользователь создан.');await load()}catch(e){report(e.message)}finally{setBusy(false)}};
$('reloadusers').onclick=async()=>{if(busy)return;setBusy(true);try{await load()}catch(e){report(e.message)}finally{setBusy(false)}};
$('logout').onclick=async()=>{try{await api('/api/v1/auth/logout',{});location.replace('/login')}catch(e){report(e.message)}};
api('/api/v1/auth/me').then(d=>{$('accountname').textContent=d.username}).catch(e=>report(e.message));load().catch(e=>report(e.message));
</script>"""
