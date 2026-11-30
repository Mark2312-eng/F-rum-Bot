const API="https://f-rum-bot.onrender.com";
const $=id=>document.getElementById(id);
let dashboardData=null, moderationData=null, peopleData=null, refreshing=false, refreshTimer=null, peopleLoading=false, panelPermissions={}, contentProducts=[], contentArticles=[], contentOrders=[];
function esc(v){return String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
function date(v){const d=new Date(v);return Number.isNaN(d.getTime())?"—":d.toLocaleString("ru-RU");}
async function request(path,options={}){const headers={...(options.headers||{})};if(options.body)headers["Content-Type"]="application/json";try{const token=sessionStorage.getItem("zentrix_panel_session");if(token)headers.Authorization="Bearer "+token;}catch{}const r=await fetch(API+path,{...options,credentials:"include",headers});if(!r.ok){let detail="";try{detail=(await r.json()).error||"";}catch{}const error=new Error(detail||(r.status===401?"Сессия завершена. Откройте Mini App заново через Telegram.":r.status===403?"У этого аккаунта нет доступа.":"Ошибка сервера ("+r.status+")."));error.status=r.status;throw error;}return r.status===204?null:r.json();}
function table(headers,rows){return rows.length?'<div class="table-wrap"><table><thead><tr>'+headers.map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody>'+rows.join('')+'</tbody></table></div>':'<p class="empty">Пока нет данных.</p>';}
function updateSearch(){const q=$("table-search").value.trim().toLocaleLowerCase("ru");document.querySelectorAll(".table-wrap tbody tr").forEach(row=>{row.hidden=!!q&&!row.textContent.toLocaleLowerCase("ru").includes(q);});}
function toast(message,type="success"){const node=$("toast");node.textContent=message;node.dataset.type=type;node.hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>{node.hidden=true;},3200);}
function renderDashboard(d,m,b,staffData,applicationData){dashboardData=d;moderationData=m;$("login-view").hidden=true;$("dashboard").hidden=false;
const s=m.summary||{};
$("stats").innerHTML=[["Группы",d.chats.length],["Открытые жалобы",s.open_reports||0],["Участники",s.members_count||0],["Действия за 7 дней",s.events_week||0]].map(([k,v])=>'<article><span>'+k+'</span><b>'+esc(v)+'</b></article>').join("");
$("groups-count").textContent=d.chats.length;$("tests-count").textContent=d.tests.length;$("results-count").textContent=d.results.length;
$("chats").innerHTML=table(["Группа","ID","Режим"],d.chats.map(x=>'<tr><td>'+esc(x.title||"Без названия")+'</td><td>'+esc(x.chat_id)+'</td><td>'+esc(x.moderation_mode)+'</td></tr>'));
$("tests-table").innerHTML=table(["Тест","Группа","Роль","Попытки","Сдано"],d.tests.map(x=>'<tr><td>#'+esc(x.id)+' · '+esc(x.title)+'</td><td>'+esc(x.chat_id)+'</td><td>'+esc(x.role_key)+'</td><td>'+esc(x.attempts)+'</td><td>'+esc(x.passed_count)+'</td></tr>'));
$("results-table").innerHTML=table(["Тест","Пользователь","Результат","Статус","Дата"],d.results.map(x=>'<tr><td>'+esc(x.test_title)+'</td><td>'+esc(x.user_id)+'</td><td>'+esc(x.score_percent)+'%</td><td><span class="status '+(x.passed?"good":"bad")+'">'+(x.passed?"Сдан":"Не сдан")+'</span></td><td>'+esc(date(x.created_at))+'</td></tr>'));
$("reports-count").textContent=m.reports.length;$("members-count").textContent=m.members.length;$("events-count").textContent=m.events.length;
$("reports-table").innerHTML=table(["№","Группа","Отправитель","На пользователя","Причина","Дата","Действие"],m.reports.map(x=>'<tr><td>#'+esc(x.id)+'</td><td>'+esc(x.chat_title||x.chat_id)+'</td><td>'+esc(x.reporter_id)+'</td><td>'+esc(x.target_id)+'</td><td class="reason-cell">'+esc(x.reason)+'</td><td>'+esc(date(x.created_at))+'</td><td><button class="button button-secondary close-report" data-report-id="'+esc(x.id)+'" type="button">Закрыть</button></td></tr>'));
$("members-table").innerHTML=table(["Участник","Группа","Роль","Сообщения","Предупреждения","Впервые замечен"],m.members.map(x=>'<tr><td>'+esc(x.display_name||x.username||x.user_id)+(x.username?' <span class="muted-cell">@'+esc(x.username)+'</span>':'')+'<div class="muted-cell">ID '+esc(x.user_id)+'</div></td><td>'+esc(x.chat_title||x.chat_id)+'</td><td>'+esc(x.role_title||"Участник")+'</td><td>'+esc(x.message_count)+'</td><td>'+esc(x.warning_count)+'</td><td>'+esc(date(x.first_seen_at))+'</td></tr>'));
$("events-table").innerHTML=table(["Группа","Действие","Модератор","Участник","Детали","Дата"],m.events.map(x=>'<tr><td>'+esc(x.chat_title||x.chat_id)+'</td><td>'+esc(x.action)+'</td><td>'+esc(x.actor_id??"Автоматически")+'</td><td>'+esc(x.target_id??"—")+'</td><td>'+esc(x.details)+'</td><td>'+esc(date(x.created_at))+'</td></tr>'));
$("blacklist-audit-count").textContent=(b.events||[]).length;$("blacklist-audit-table").innerHTML=table(["Пользователь","Действие","Кто изменил","Причина","Дата"],(b.events||[]).map(x=>'<tr><td>'+esc(x.target_id)+'</td><td>'+esc(({add:"Добавлен",update:"Обновлена запись",remove:"Удалён"})[x.action]||x.action)+'</td><td>'+esc(x.actor_id)+'</td><td class="reason-cell">'+esc(x.reason||"—")+'</td><td>'+esc(date(x.created_at))+'</td></tr>'));if(staffData){$("system-staff-count").textContent=(staffData.staff||[]).length;$("system-staff-history-count").textContent=(staffData.history||[]).length;$("system-staff-table").innerHTML=table(["Telegram ID","Должность","Назначил","Назначена"],(staffData.staff||[]).map(x=>'<tr><td>'+esc(x.user_id)+'</td><td>'+esc(x.role_key)+'</td><td>'+esc(x.assigned_by)+'</td><td>'+esc(date(x.assigned_at))+'</td></tr>'));$("system-staff-history").innerHTML=table(["Кто изменил","Участник","Действие","Детали","Дата"],(staffData.history||[]).map(x=>'<tr><td>'+esc(x.actor_id)+'</td><td>'+esc(x.target_id)+'</td><td>'+esc(x.action)+'</td><td>'+esc(x.details||"—")+'</td><td>'+esc(date(x.created_at))+'</td></tr>'));}else{$("system-staff-count").textContent="Только владелец";$("system-staff-history-count").textContent="";$("system-staff-table").innerHTML='<p class="empty">Раздел доступен только владельцу бота.</p>';$("system-staff-history").innerHTML="";}if(applicationData){const items=applicationData.applications||[];$("staff-applications-count").textContent=items.filter(x=>x.status==="pending").length+" ожидают";$("staff-applications-table").innerHTML=table(["№","Кандидат","Роль","Опыт","Мотивация","Статус","Собеседование","Решение","Дата"],items.map(x=>'<tr><td>#'+esc(x.id)+'</td><td>'+esc(x.username?'@'+x.username:x.user_id)+'<div class="muted-cell">ID '+esc(x.user_id)+'</div></td><td>'+esc(({helper:"Помощник",moderator:"Модератор",support:"Поддержка"})[x.requested_role]||x.requested_role)+'</td><td class="reason-cell">'+esc(x.experience)+'</td><td class="reason-cell">'+esc(x.motivation)+'</td><td>'+esc(({pending:"На рассмотрении",approved:"Одобрена",rejected:"Отклонена"})[x.status]||x.status)+'</td><td>'+(x.interview_at?esc(date(x.interview_at))+" · "+esc(x.interview_status==="completed"?"оценка "+x.interview_score+"/5":"назначено"):"—")+(x.status==="pending"?'<div><button class="button button-secondary staff-interview-schedule" data-id="'+esc(x.id)+'" type="button">Назначить</button> '+(x.interview_status==="scheduled"?'<button class="button button-secondary staff-interview-result" data-id="'+esc(x.id)+'" type="button">Оценить</button>':"")+"</div>":"")+"</td><td>"+(x.status==="pending"?'<button class="button button-secondary staff-app-review" data-id="'+esc(x.id)+'" data-action="approved" type="button">Одобрить</button> <button class="button button-quiet staff-app-review" data-id="'+esc(x.id)+'" data-action="rejected" type="button">Отклонить</button>':(x.status==="approved"&&!x.assigned_role?'<button class="button button-secondary staff-app-assign-role" data-id="'+esc(x.id)+'" type="button">Назначить должность</button>':(x.assigned_role?'Назначено: '+esc(x.assigned_role):esc(x.review_note||"—"))))+'</td><td>'+esc(date(x.created_at))+'</td></tr>'));$("staff-applications-history-count").textContent=(applicationData.events||[]).length;$("staff-applications-history").innerHTML=table(["Заявка","Кандидат","Событие","Кто","Комментарий","Дата"],(applicationData.events||[]).map(e=>'<tr><td>#'+esc(e.application_id)+'</td><td>'+esc(e.user_id)+'</td><td>'+esc(({submitted:"Подана",approved:"Одобрена",rejected:"Отклонена",interview_scheduled:"Назначено собеседование",interview_completed:"Собеседование завершено"})[e.action]||e.action)+'</td><td>'+esc(e.actor_id)+'</td><td>'+esc(e.details||"—")+'</td><td>'+esc(date(e.created_at))+'</td></tr>'));}else{$("staff-applications-count").textContent="Только владелец";$("staff-applications-table").innerHTML='<p class="empty">Очередь заявок доступна только владельцу бота.</p>';$("staff-applications-history-count").textContent="";$("staff-applications-history").innerHTML="";}$("updated-at").textContent="ОБНОВЛЕНО · "+new Date().toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit"});$("dashboard-error").textContent="";renderSystemStaffAdmin(staffData);updateSearch();}
function renderPeople(data){
  peopleData=data;
  const chatSelect=$("people-chat");
  const previous=chatSelect.value;
  chatSelect.innerHTML='<option value="">Все группы · только просмотр</option>'+data.chats.map(c=>'<option value="'+esc(c.chat_id)+'">'+esc(c.title||c.chat_id)+'</option>').join("");
  chatSelect.value=data.selected_chat_id?String(data.selected_chat_id):(previous&&data.chats.some(c=>String(c.chat_id)===previous)?previous:"");
  $("people-count").textContent=data.members.length+" записей";
  $("role-catalog").innerHTML=data.roles.length?'<span class="catalog-label">РОЛИ ГРУППЫ</span>'+data.roles.map(r=>'<span class="role-chip">'+esc(r.title)+' <b>'+esc(r.priority)+'</b>'+(r.is_system?' · системная':'')+'</span>').join(""):'<span class="catalog-label">Выберите группу, чтобы увидеть доступные роли</span>';
  $("people-table").innerHTML=table(["Участник","Активность","Предупреждения","Текущая роль","Назначение"],data.members.map(x=>{
    const canEdit=!!data.selected_chat_id;
    const selector=canEdit?'<select class="role-select" aria-label="Новая роль для '+esc(x.user_id)+'"><option value="">Выберите роль</option>'+data.roles.map(r=>'<option value="'+esc(r.role_key)+'">'+esc(r.title)+' · '+esc(r.priority)+'</option>').join("")+'</select>':'<span class="muted-cell">Только просмотр</span>';
    const actions=canEdit?'<button class="button button-secondary assign-member-role" data-user-id="'+esc(x.user_id)+'" type="button">Назначить</button>'+(x.role_key?'<button class="button button-quiet remove-member-role" data-user-id="'+esc(x.user_id)+'" type="button">Снять</button>':''):'—';
    const historyButton='<button class="button button-quiet member-history" data-chat-id="'+esc(x.chat_id)+'" data-user-id="'+esc(x.user_id)+'" type="button">История</button>';
    return '<tr><td>'+esc(x.display_name||x.username||x.user_id)+(x.username?' <span class="muted-cell">@'+esc(x.username)+'</span>':'')+'<div class="muted-cell">ID '+esc(x.user_id)+' · '+esc(x.chat_title||"")+'</div></td><td>'+esc(x.message_count)+' сообщений<div class="muted-cell">С нами с '+esc(date(x.first_seen_at))+'</div></td><td>'+esc(x.warning_count)+'</td><td>'+esc(x.role_title||"Участник")+' <span class="muted-cell">приоритет '+esc(x.priority)+'</span></td><td><div class="role-actions">'+historyButton+selector+actions+'</div></td></tr>';
  })); 
}
async function loadMemberHistory(chatId,userId,filters={}){
  const node=$("member-history");
  node.hidden=false;
  node.innerHTML='<p class="empty"><span class="spinner"></span> Загружаем историю участника…</p>';
  node.scrollIntoView({behavior:"smooth",block:"nearest"});
  const params=new URLSearchParams();
  if(filters.category)params.set("category",filters.category);
  if(filters.actor_id)params.set("actor_id",filters.actor_id);
  try{
    const suffix=params.toString()?"?"+params.toString():"";
    const data=await request("/api/members/"+encodeURIComponent(chatId)+"/"+encodeURIComponent(userId)+"/history"+suffix);
    const m=data.member;
    node.innerHTML='<div class="member-history-head"><div><b>'+esc(m.display_name||m.username||m.user_id)+'</b><small>'+esc(m.chat_title||m.chat_id)+' · ID '+esc(m.user_id)+(m.username?' · @'+esc(m.username):'')+'</small></div><button class="button button-quiet" id="close-member-history" type="button">Скрыть</button></div><div class="member-history-stats"><span>Сообщения <b>'+esc(m.message_count)+'</b></span><span>Предупреждения <b>'+esc(m.warning_count)+'</b></span><span>Роль <b>'+esc(m.role_title)+' · '+esc(m.priority)+'</b></span><span>В группе с <b>'+esc(date(m.first_seen_at))+'</b></span></div><div class="member-history-filters"><label>Тип события<select id="member-history-category"><option value="">Все события</option><option value="moderation">Модерация</option><option value="roles">Изменения ролей</option></select></label><label>Модератор (Telegram ID)<input id="member-history-actor" type="number" min="1" inputmode="numeric" placeholder="Любой модератор"></label><button class="button button-secondary" id="member-history-apply" type="button">Применить</button></div>'+table(["Тип","Действие","Модератор","Детали","Дата"],data.events.map(e=>'<tr><td>'+esc(e.category==="roles"?"Роли":"Модерация")+'</td><td>'+esc(e.action)+'</td><td>'+esc(e.actor_id??"Автоматически")+'</td><td>'+esc(e.details||"—")+'</td><td>'+esc(date(e.created_at))+'</td></tr>'))+(data.events.length?'':'<p class="empty">По выбранным фильтрам записей нет.</p>');
    $("member-history-category").value=filters.category||"";
    $("member-history-actor").value=filters.actor_id||"";
    $("close-member-history").addEventListener("click",()=>{node.hidden=true;node.innerHTML="";});
    $("member-history-apply").addEventListener("click",()=>{
      loadMemberHistory(chatId,userId,{
        category:$("member-history-category").value,
        actor_id:$("member-history-actor").value.trim()
      });
    });
    $("member-history-actor").addEventListener("keydown",event=>{
      if(event.key==="Enter")$("member-history-apply").click();
    });
  }catch(error){node.innerHTML='<p class="notice">'+esc(error.message)+'</p>';}
}
async function loadPeople(){
  if(peopleLoading)return;
  peopleLoading=true;
  const chatId=$("people-chat").value;
  const q=$("people-search").value.trim();
  const params=new URLSearchParams();
  if(chatId)params.set("chat_id",chatId);
  if(q)params.set("q",q);
  $("people-table").innerHTML='<p class="empty"><span class="spinner"></span> Загружаем участников…</p>';
  try{const data=await request("/api/people"+(params.toString()?"?"+params.toString():""));renderPeople(data);}
  catch(e){$("people-table").innerHTML='<p class="notice">'+esc(e.message)+'</p>';}
  finally{peopleLoading=false;}
}

async function loadDashboard(){if(refreshing||$("dashboard").hidden)return;refreshing=true;$("refresh").disabled=true;$("refresh").textContent="Обновление…";try{const owner=!!panelPermissions.owner;const canOverview=owner||!!panelPermissions.staff_view||!!panelPermissions.testing_review||!!panelPermissions.testing_manage;const canModeration=owner||!!panelPermissions.moderation||!!panelPermissions.reports;const emptyModeration={summary:{open_reports:0,events_week:0,members_count:0,warned_members:0},reports:[],events:[],members:[]};const [d,m,b,s,a]=await Promise.all([canOverview?request("/api/dashboard"):{chats:[],tests:[],results:[]},canModeration?request("/api/moderation"):emptyModeration,owner?request("/api/blacklist/history").catch(()=>({events:[]})):{events:[]},owner?request("/api/system/staff").catch(()=>null):null,owner?request("/api/support/staff/applications").catch(()=>null):null]);renderDashboard(d,m,b,s,a);if(owner)await loadPeople();if(panelPermissions.support)await loadSupportQueue();if(owner)await loadContentAdmin();}catch(e){$("dashboard-error").textContent=e.message;if(e.message.includes("Сначала войдите"))stopAutoRefresh();}finally{refreshing=false;$("refresh").disabled=false;$("refresh").textContent="↻ Обновить";}}
function startAutoRefresh(){stopAutoRefresh();refreshTimer=setInterval(()=>{if(!document.hidden)loadDashboard();},60000);}
function stopAutoRefresh(){if(refreshTimer){clearInterval(refreshTimer);refreshTimer=null;}}
function exportCsv(){const tables=[...document.querySelectorAll(".table-wrap table")];if(!tables.length){toast("Нет данных для экспорта.","error");return;}const lines=[];for(const t of tables){const title=t.closest(".block")?.querySelector("h2")?.textContent||"Раздел";lines.push([title]);for(const row of t.querySelectorAll("tr")){if(row.hidden)continue;const cells=[...row.querySelectorAll("th,td")].map(cell=>{let value=cell.innerText.replace(/\s+/g," ").trim();if(/^[=+@-]/.test(value))value="'"+value;return '"'+value.replace(/"/g,'""')+'"';});lines.push(cells);}lines.push([]);}const csv="\uFEFF"+lines.map(row=>row.join(";")).join("\r\n");const blob=new Blob([csv],{type:"text/csv;charset=utf-8"});const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="vise-russia-panel-"+new Date().toISOString().slice(0,10)+".csv";document.body.append(a);a.click();a.remove();URL.revokeObjectURL(url);toast("Экспорт CSV подготовлен.");}
window.onTelegramAuth=async user=>{try{$("message").textContent="Проверяем Telegram-аккаунт…";const auth=await request("/api/auth/telegram",{method:"POST",body:JSON.stringify(user)});if(auth.session_token)sessionStorage.setItem("zentrix_panel_session",auth.session_token);const me=await request("/api/me");if(!me.authenticated)throw new Error("Telegram подтвердил аккаунт, но сессию панели создать не удалось.");panelPermissions=me.permissions||{};applyPanelPermissions(panelPermissions);$("login-view").hidden=true;$("dashboard").hidden=false;await loadDashboard();startAutoRefresh();}catch(e){$("message").textContent=e.message;}};
function applyPanelPermissions(permissions){
  const allowed = value => String(value || "").split("|").some(key => permissions[key] === true);
  document.querySelectorAll("[data-panel-section]").forEach(link => {
    const sectionId = link.dataset.panelSection;
    const visible = allowed(link.dataset.panelPermission);
    link.hidden = !visible;
    link.style.display = visible ? "" : "none";
    const section = document.getElementById(sectionId);
    if (section) {
      section.hidden = !visible;
      section.style.display = visible ? "" : "none";
    }
  });
  document.querySelectorAll(".nav-group").forEach(group => {
    const links = [...group.querySelectorAll("a[data-panel-section]")];
    const visible = links.some(link => !link.hidden);
    group.hidden = !visible;
    group.style.display = visible ? "" : "none";
  });
  const overviewVisible = permissions.owner || permissions.staff_view;
  for (const id of ["stats","overview"]) {
    const node = $(id);
    if (node) { node.hidden = !overviewVisible; node.style.display = overviewVisible ? "" : "none"; }
  }
}

async function loadContentAdmin(){
  try{
    const [products,articles,orders]=await Promise.all([request("/api/content/admin/products"),request("/api/content/admin/articles"),request("/api/content/admin/orders")]);
    contentProducts=products.products||[];
    contentArticles=articles.articles||[];
    contentOrders=orders.orders||[];
    renderProductAdmin();
    renderArticleAdmin();
    renderOrdersAdmin();
  }catch(error){
    $("product-admin-list").innerHTML='<p class="notice">'+esc(error.message)+'</p>';
    $("article-admin-list").innerHTML='<p class="notice">'+esc(error.message)+'</p>';
    $("orders-admin-list").innerHTML='<p class="notice">'+esc(error.message)+'</p>';
  }
}
function renderProductAdmin(){
  $("product-admin-list").innerHTML=table(["Товар","Категория","Цена","Статус","Действие"],contentProducts.map(item=>'<tr><td>'+esc(item.title)+'<small>'+esc(item.slug)+'</small></td><td>'+esc(item.category||"—")+'</td><td>'+esc(item.price_label||"—")+'</td><td>'+ (item.is_active?'Активен':'Скрыт')+'</td><td><button class="button button-secondary product-edit" type="button" data-product-id="'+esc(item.id)+'">Изменить</button> <button class="button button-secondary product-toggle" type="button" data-product-id="'+esc(item.id)+'">'+(item.is_active?'Скрыть':'Показать')+'</button></td></tr>'));
}
function renderOrdersAdmin(){
  const labels={new:"Новая",processing:"В работе",completed:"Выполнена",cancelled:"Отменена"};
  $("orders-admin-list").innerHTML=table(["№","Товар","Контакт","Комментарий","Создана","Статус"],contentOrders.map(item=>{
    const options=Object.entries(labels).map(([value,label])=>'<option value="'+value+'"'+(item.status===value?' selected':'')+'>'+label+'</option>').join("");
    const handle=String(item.telegram_username||"").replace(/^@/,"");
    return '<tr><td>#'+esc(item.id)+'</td><td>'+esc(item.product_title)+'</td><td><a href="https://t.me/'+encodeURIComponent(handle)+'" target="_blank" rel="noopener">@'+esc(handle)+'</a></td><td>'+esc(item.note||"—")+'</td><td>'+esc(date(item.created_at))+'</td><td><select class="order-status" data-order-id="'+esc(item.id)+'">'+options+'</select></td></tr>';
  }));
}
function renderArticleAdmin(){
  $("article-admin-list").innerHTML=table(["Статья","Категория","Статус","Telegraph","Действие"],contentArticles.map(item=>{
    let actions='<button class="button button-secondary article-edit" type="button" data-article-id="'+esc(item.id)+'">Изменить</button> ';
    if(item.status!=="published")actions+='<button class="button button-secondary article-publish" type="button" data-article-id="'+esc(item.id)+'">Опубликовать на сайте</button>';
    if(item.status==="published")actions+='<button class="button button-secondary article-archive" type="button" data-article-id="'+esc(item.id)+'">В архив</button>';
    actions+='<button class="button button-secondary article-telegraph" type="button" data-article-id="'+esc(item.id)+'">'+(item.telegraph_url?"Обновить Telegraph":"Опубликовать в Telegraph")+'</button>';
    const telegraph=item.telegraph_url?'<a href="'+esc(item.telegraph_url)+'" target="_blank" rel="noopener noreferrer">Открыть ↗</a>':"—";
    return '<tr><td>'+esc(item.title)+'<small>'+esc(item.slug)+'</small></td><td>'+esc(item.category||"—")+'</td><td>'+esc(item.status)+'</td><td>'+telegraph+'</td><td>'+actions+'</td></tr>';
  }));
}
$("product-form").addEventListener("submit",async event=>{
  event.preventDefault();const form=event.currentTarget;const data=Object.fromEntries(new FormData(form).entries());const id=data.id;delete data.id;data.sort_order=Number(data.sort_order||0);data.is_active=data.is_active==="true";
  const button=form.querySelector('button[type="submit"]');button.disabled=true;
  try{await request(id?"/api/content/admin/products/"+id:"/api/content/admin/products",{method:id?"PATCH":"POST",body:JSON.stringify(data)});form.reset();form.elements.sort_order.value="0";form.elements.is_active.value="true";button.textContent="Добавить товар";toast(id?"Изменения товара сохранены.":"Товар добавлен в каталог.");await loadContentAdmin();}
  catch(error){toast(error.message,"error");}finally{button.disabled=false;}
});
$("article-form").addEventListener("submit",async event=>{
  event.preventDefault();const form=event.currentTarget;const data=Object.fromEntries(new FormData(form).entries());const id=data.id;delete data.id;
  const button=form.querySelector('button[type="submit"]');button.disabled=true;
  try{await request(id?"/api/content/admin/articles/"+id:"/api/content/admin/articles",{method:id?"PATCH":"POST",body:JSON.stringify(data)});form.reset();button.textContent="Сохранить черновик";toast(id?"Изменения статьи сохранены.":"Черновик статьи сохранён.");await loadContentAdmin();}
  catch(error){toast(error.message,"error");}finally{button.disabled=false;}
});
$("product-admin-list").addEventListener("click",async event=>{
  const edit=event.target.closest(".product-edit");
  if(edit){const item=contentProducts.find(product=>String(product.id)===edit.dataset.productId);if(!item)return;const form=$("product-form");for(const key of ["id","slug","title","category","price_label","image_url","description","sort_order"])form.elements[key].value=item[key]??"";form.elements.is_active.value=String(item.is_active);form.querySelector('button[type="submit"]').textContent="Сохранить товар";form.scrollIntoView({behavior:"smooth",block:"center"});return;}
  const button=event.target.closest(".product-toggle");if(!button)return;
  const item=contentProducts.find(product=>String(product.id)===button.dataset.productId);if(!item)return;
  button.disabled=true;
  try{await request("/api/content/admin/products/"+item.id,{method:"PATCH",body:JSON.stringify({...item,is_active:!item.is_active})});toast("Видимость товара обновлена.");await loadContentAdmin();}
  catch(error){toast(error.message,"error");button.disabled=false;}
});
$("article-admin-list").addEventListener("click",async event=>{
  const edit=event.target.closest(".article-edit");
  if(edit){const item=contentArticles.find(article=>String(article.id)===edit.dataset.articleId);if(!item)return;const form=$("article-form");for(const key of ["id","slug","title","category","cover_url","excerpt","body"])form.elements[key].value=item[key]??"";form.querySelector('button[type="submit"]').textContent="Сохранить изменения";form.scrollIntoView({behavior:"smooth",block:"center"});return;}
  const publish=event.target.closest(".article-publish");const archive=event.target.closest(".article-archive");const telegraph=event.target.closest(".article-telegraph");const button=publish||archive||telegraph;if(!button)return;
  button.disabled=true;const id=button.dataset.articleId;
  try{
    if(telegraph){
      const result=await request("/api/content/admin/articles/"+id+"/telegraph",{method:"POST"});
      toast(result.telegraph?.url?"Telegraph: публикация сохранена.":"Публикация выполнена.");
    }else{
      await request("/api/content/admin/articles/"+id+(publish?"/publish":"/archive"),{method:"POST"});
      toast(publish?"Статья опубликована на сайте.":"Статья перемещена в архив.");
    }
    await loadContentAdmin();
  }catch(error){toast(error.message,"error");button.disabled=false;}
});

$("orders-admin-list").addEventListener("change",async event=>{
  const select=event.target.closest(".order-status");if(!select)return;
  const order=contentOrders.find(item=>String(item.id)===select.dataset.orderId);if(!order)return;
  const previous=order.status;select.disabled=true;
  try{await request("/api/content/admin/orders/"+order.id,{method:"PATCH",body:JSON.stringify({status:select.value})});toast("Статус заявки обновлён.");await loadContentAdmin();}
  catch(error){select.value=previous;toast(error.message,"error");select.disabled=false;}
});
$("orders-refresh").addEventListener("click",loadContentAdmin);

async function init(){
  try{
    const webApp=window.Telegram?.WebApp;
    if(webApp){webApp.ready();webApp.expand();}
    // Reuse an existing signed session. An expired session must not block a fresh Telegram WebApp login.
    let existing=null;
    try{
      existing=await request("/api/me");
    }catch(error){
      if(error.status!==401)throw error;
      try{sessionStorage.removeItem("zentrix_panel_session");}catch{}
    }
    if(existing?.authenticated){
      panelPermissions=existing.permissions||{};
      applyPanelPermissions(panelPermissions);
      $("login-view").hidden=true;
      $("dashboard").hidden=false;
      await loadDashboard();
      startAutoRefresh();
      return;
    }
    const initData=webApp?.initData;
    if(initData){
      $("login-widget").innerHTML='<p class="notice"><span class="spinner"></span> Подтверждаем вход через Telegram…</p>';
      const auth=await request("/api/auth/telegram-webapp",{method:"POST",body:JSON.stringify({init_data:initData})});
      if(auth.session_token)sessionStorage.setItem("zentrix_panel_session",auth.session_token);
      const me=await request("/api/me");
      if(!me.authenticated)throw new Error("Telegram подтвердил запуск, но сессия панели не создана. Закройте Mini App и откройте его заново.");
      panelPermissions=me.permissions||{};
      applyPanelPermissions(panelPermissions);
      $("login-view").hidden=true;
      $("dashboard").hidden=false;
      await loadDashboard();
      startAutoRefresh();
      return;
    }
    if(webApp){
      $("login-widget").innerHTML='<p class="notice">Telegram не передал данные авторизации. Закройте это окно и откройте Mini App кнопкой «Открыть Mini App ZENTRIX» в чате бота.</p><a class="button button-secondary" href="https://t.me/ViseRussiaHelpForumBot" target="_blank" rel="noopener">Открыть бота в Telegram</a>';
      return;
    }
    const cfg=await request("/api/config");
    if(!cfg.bot_username){
      $("login-widget").innerHTML='<p class="notice">Вход пока не настроен. Проверьте PANEL_BOT_USERNAME и домен Telegram Login в BotFather.</p>';
      return;
    }
    const s=document.createElement("script");
    s.async=true;
    s.src="https://telegram.org/js/telegram-widget.js?22";
    s.dataset.telegramLogin=cfg.bot_username;
    s.dataset.size="large";
    s.dataset.radius="8";
    s.dataset.userpic="false";
    s.dataset.onauth="onTelegramAuth(user)";
    $("login-widget").replaceChildren(s);
  }catch(e){
    $("login-widget").innerHTML='<p class="notice">Не удалось выполнить вход. Проверьте подключение и повторно откройте панель.</p>';
    $("message").textContent=e.message;
  }
}
$("logout").addEventListener("click",async()=>{try{stopAutoRefresh();await request("/api/logout",{method:"POST"});try{sessionStorage.removeItem("zentrix_panel_session");}catch{}location.reload();}catch(e){$("dashboard-error").textContent=e.message;}});
$("refresh").addEventListener("click",loadDashboard);$("export-csv").addEventListener("click",exportCsv);$("table-search").addEventListener("input",updateSearch);
$("reports-table").addEventListener("click",async event=>{const button=event.target.closest(".close-report");if(!button)return;const id=button.dataset.reportId;if(!id)return;button.disabled=true;button.textContent="Закрываем…";try{await request("/api/reports/"+encodeURIComponent(id)+"/close",{method:"POST"});toast("Жалоба #"+id+" закрыта.");await loadDashboard();}catch(e){$("dashboard-error").textContent=e.message;button.disabled=false;button.textContent="Закрыть";}});
$("people-chat").addEventListener("change",loadPeople);
$("people-find").addEventListener("click",loadPeople);
$("people-search").addEventListener("keydown",event=>{if(event.key==="Enter"){event.preventDefault();loadPeople();}});
$("people-table").addEventListener("click",async event=>{
  const history=event.target.closest(".member-history");
  if(history){loadMemberHistory(history.dataset.chatId,history.dataset.userId);return;}
  const assign=event.target.closest(".assign-member-role");
  const remove=event.target.closest(".remove-member-role");
  const button=assign||remove;if(!button)return;
  const userId=button.dataset.userId,chatId=$("people-chat").value;
  if(!chatId){toast("Сначала выберите группу.","error");return;}
  const row=button.closest("tr");
  const roleKey=assign?row.querySelector(".role-select")?.value:"";
  if(assign&&!roleKey){toast("Выберите роль для назначения.","error");return;}
  button.disabled=true;button.textContent=assign?"Назначаем…":"Снимаем…";
  try{
    await request(assign?"/api/members/role":"/api/members/role/remove",{method:"POST",body:JSON.stringify({chat_id:chatId,user_id:userId,...(assign?{role_key:roleKey}:{})})});
    toast(assign?"Роль назначена.":"Роль снята.");
    await loadDashboard();
  }catch(e){toast(e.message,"error");button.disabled=false;button.textContent=assign?"Назначить":"Снять";}
});

document.querySelectorAll(".dash-nav a").forEach(link=>link.addEventListener("click",()=>{document.querySelectorAll(".dash-nav a").forEach(x=>x.classList.remove("active"));link.classList.add("active");}));
document.addEventListener("keydown",event=>{if(event.key==="/"&&!event.ctrlKey&&!event.metaKey&&!event.altKey&&!["INPUT","TEXTAREA"].includes(document.activeElement.tagName)){event.preventDefault();$("table-search").focus();}if(event.key==="Escape"&&document.activeElement===$("table-search")){$("table-search").value="";updateSearch();}});
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&!$("dashboard").hidden)loadDashboard();});

let supportQueueData=[];
let selectedSupportTicket=null;
async function loadSupportQueue(){
  const node=$("support-queue");if(!node)return;
  try{
    const data=await request("/api/support/staff/tickets");
    supportQueueData=data.tickets||[];
    $("support-count").textContent=supportQueueData.filter(x=>x.status!=="closed").length;
    renderSupportQueue();
  }catch(error){node.innerHTML='<p class="empty">'+esc(error.message)+'</p>';}
}
function renderSupportQueue(){
  const filter=$("support-filter")?.value||"active";
  const rows=supportQueueData.filter(ticket=>filter==="all"||(filter==="closed"?ticket.status==="closed":ticket.status!=="closed"));
  $("support-queue").innerHTML=rows.length?rows.map(ticket=>'<button class="support-queue-item '+(String(ticket.id)===String(selectedSupportTicket)?'active':'')+'" data-support-id="'+esc(ticket.id)+'" type="button"><span><b>#'+esc(ticket.id)+' · '+esc(ticket.subject)+'</b><small>'+esc(ticket.username?'@'+ticket.username:'ID '+ticket.user_id)+' · '+esc(ticket.status)+'</small><em>'+esc(ticket.last_message||'')+'</em></span><i>›</i></button>').join(""):'<p class="empty">Обращений в этой категории нет.</p>';
}
async function openSupportTicket(id){
  selectedSupportTicket=String(id);renderSupportQueue();
  const node=$("support-conversation");node.innerHTML='<p class="empty">Загружаем переписку…</p>';
  try{
    const data=await request("/api/support/staff/tickets/"+encodeURIComponent(id));
    node.innerHTML='<div class="support-conversation-head"><div><b>Обращение #'+esc(data.ticket.id)+' · '+esc(data.ticket.subject)+'</b><small>Пользователь: '+esc(data.ticket.username?'@'+data.ticket.username:data.ticket.user_id)+' · '+esc(data.ticket.status)+' · '+(data.ticket.assigned_to?'Ответственный: '+esc(data.ticket.assigned_to):'Не назначено')+'</small></div><div class="support-head-actions">'+(data.ticket.status!=="closed"?(data.ticket.assigned_to?'':'<button class="button button-quiet" id="support-assign-ticket" type="button">Взять себе</button>')+'<button class="button button-quiet" id="support-close-ticket" type="button">Закрыть</button>':'<span class="status good">Закрыто</span>')+'</div></div><div class="support-conversation-messages">'+data.messages.map(message=>'<article class="support-chat-message '+(message.author_role==="staff"?"staff":"user")+'"><small>'+(message.author_role==="staff"?"Сотрудник #"+esc(message.author_id):"Пользователь")+' · '+esc(date(message.created_at))+'</small><p>'+esc(message.body)+'</p></article>').join("")+'</div>'+(data.ticket.status!=="closed"?'<form id="support-staff-reply"><textarea name="message" maxlength="2000" rows="3" required placeholder="Ответ пользователю…"></textarea><button class="button button-secondary" type="submit">Отправить ответ</button></form>':'<p class="empty">Обращение закрыто.</p>');
    $("support-assign-ticket")?.addEventListener("click",async()=>{
      try{await request("/api/support/staff/tickets/"+encodeURIComponent(id)+"/assign",{method:"POST"});toast("Обращение назначено вам.");await openSupportTicket(id);await loadSupportQueue();}
      catch(error){toast(error.message,"error");}
    });
    $("support-staff-reply")?.addEventListener("submit",async event=>{
      event.preventDefault();const form=event.currentTarget;const message=form.elements.message.value.trim();if(!message)return;
      const button=form.querySelector("button");button.disabled=true;
      try{await request("/api/support/staff/tickets/"+encodeURIComponent(id)+"/messages",{method:"POST",body:JSON.stringify({message})});toast("Ответ отправлен пользователю.");await openSupportTicket(id);await loadSupportQueue();}
      catch(error){toast(error.message,"error");button.disabled=false;}
    });
    $("support-close-ticket")?.addEventListener("click",async()=>{
      try{await request("/api/support/staff/tickets/"+encodeURIComponent(id)+"/close",{method:"POST"});toast("Обращение закрыто.");await loadSupportQueue();await openSupportTicket(id);}
      catch(error){toast(error.message,"error");}
    });
  }catch(error){node.innerHTML='<p class="empty">'+esc(error.message)+'</p>';}
}
$("staff-applications-table")?.addEventListener("click",async event=>{const schedule=event.target.closest(".staff-interview-schedule");const result=event.target.closest(".staff-interview-result");if(!schedule&&!result)return;const id=(schedule||result).dataset.id;if(schedule){const local=window.prompt("Дата и время собеседования (например, 2026-12-01T18:30):","");if(!local)return;const parsed=new Date(local);if(Number.isNaN(parsed.getTime())){toast("Некорректная дата и время.","error");return;}schedule.disabled=true;try{await request("/api/support/staff/applications/"+encodeURIComponent(id)+"/interview",{method:"POST",body:JSON.stringify({scheduled_at:parsed.toISOString()})});toast("Собеседование назначено, кандидат уведомлён.");await loadDashboard();}catch(error){toast(error.message,"error");schedule.disabled=false;}}else{const raw=window.prompt("Оценка от 1 до 5:","5");if(raw===null)return;const feedback=window.prompt("Комментарий по итогам собеседования:","");if(feedback===null)return;result.disabled=true;try{await request("/api/support/staff/applications/"+encodeURIComponent(id)+"/interview/result",{method:"POST",body:JSON.stringify({score:raw,feedback})});toast("Оценка сохранена, кандидат уведомлён.");await loadDashboard();}catch(error){toast(error.message,"error");result.disabled=false;}}});
$("staff-applications-table")?.addEventListener("click",async event=>{const assign=event.target.closest(".staff-app-assign-role");if(!assign)return;const id=assign.dataset.id;if(!window.confirm("Назначить системную должность согласно одобренной заявке?"))return;assign.disabled=true;try{const result=await request("/api/support/staff/applications/"+encodeURIComponent(id)+"/assign-role",{method:"POST"});toast("Назначена системная должность: "+result.role_key);await loadDashboard();}catch(error){toast(error.message,"error");assign.disabled=false;}});
$("staff-applications-table")?.addEventListener("click",async event=>{const button=event.target.closest(".staff-app-review");if(!button)return;const id=button.dataset.id,action=button.dataset.action;if(!id||!action)return;const note=window.prompt(action==="approved"?"Комментарий к одобрению (необязательно):":"Причина отказа (необязательно):","");if(note===null)return;button.disabled=true;try{await request("/api/support/staff/applications/"+encodeURIComponent(id)+"/review",{method:"POST",body:JSON.stringify({action,note})});toast(action==="approved"?"Заявка одобрена. Назначение роли выполняется отдельно.":"Заявка отклонена.");await loadDashboard();}catch(error){toast(error.message,"error");button.disabled=false;}});
$("support-queue")?.addEventListener("click",event=>{const button=event.target.closest("[data-support-id]");if(button)openSupportTicket(button.dataset.supportId);});
$("support-filter")?.addEventListener("change",renderSupportQueue);
$("support-reload")?.addEventListener("click",loadSupportQueue);

init();

function renderSystemStaffAdmin(data){
  const form=$("system-staff-assign"),select=$("system-staff-role"),catalog=$("system-staff-role-catalog");
  if(!form||!select||!catalog)return;
  if(!data){form.hidden=true;catalog.textContent="Управление доступно только владельцу.";return;}
  form.hidden=false;
  const groups={};
  (data.roles||[]).forEach(role=>(groups[role.department_title]??=[]).push(role));
  select.innerHTML='<option value="">Выберите должность</option>'+Object.entries(groups).map(([name,roles])=>'<optgroup label="'+esc(name)+'">'+roles.map(role=>'<option value="'+esc(role.key)+'">'+esc(role.title)+' · ранг '+esc(role.rank)+'</option>').join("")+'</optgroup>').join("");
  catalog.innerHTML=Object.entries(groups).map(([name,roles])=>'<span class="catalog-label">'+esc(name)+'</span>'+roles.map(role=>'<span class="role-chip" title="'+esc((role.permissions||[]).join(", ")||"Без дополнительных полномочий")+'">'+esc(role.title)+'</span>').join("")).join("");
  $("system-staff-table").innerHTML=table(["Telegram ID","Должность","Назначил","Назначена","Действие"],(data.staff||[]).map(member=>'<tr><td>'+esc(member.user_id)+'</td><td>'+esc(member.role_title||member.role_key)+'</td><td>'+esc(member.assigned_by)+'</td><td>'+esc(date(member.assigned_at))+'</td><td><button class="button button-quiet system-staff-remove" data-user-id="'+esc(member.user_id)+'" type="button">Снять</button></td></tr>'));
}
$("system-staff-assign")?.addEventListener("submit",async event=>{
  event.preventDefault();const form=event.currentTarget;const button=form.querySelector("button");const user_id=form.elements.user_id.value.trim();const role_key=form.elements.role_key.value;
  if(!/^[1-9][0-9]{0,19}$/.test(user_id)||!role_key){toast("Проверьте Telegram ID и должность.","error");return;}
  button.disabled=true;
  try{await request("/api/system/staff",{method:"POST",body:JSON.stringify({user_id,role_key})});toast("Системная должность назначена.");form.reset();await loadDashboard();}
  catch(error){toast(error.message,"error");}
  finally{button.disabled=false;}
});
$("system-staff-table")?.addEventListener("click",async event=>{
  const button=event.target.closest(".system-staff-remove");if(!button)return;
  const user_id=button.dataset.userId;if(!user_id||!window.confirm("Снять системную должность у пользователя "+user_id+"?"))return;
  button.disabled=true;
  try{await request("/api/system/staff/remove",{method:"POST",body:JSON.stringify({user_id})});toast("Системная должность снята.");await loadDashboard();}
  catch(error){toast(error.message,"error");button.disabled=false;}
});


/* Progressive dashboard motion and active section navigation. */
(() => {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const reveal = () => {
    const nodes = document.querySelectorAll('#dashboard .stats article, #dashboard .block');
    if (reduced || !('IntersectionObserver' in window)) {
      nodes.forEach(node => node.classList.add('motion-visible'));
      return;
    }
    const observer = new IntersectionObserver((entries, current) => {
      entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('motion-visible');
        current.unobserve(entry.target);
      });
    }, { threshold: 0.08, rootMargin: '0px 0px -24px 0px' });
    nodes.forEach(node => observer.observe(node));
  };
  const navLinks = [...document.querySelectorAll('.dash-nav a[href^="#"]')];
  if ('IntersectionObserver' in window && navLinks.length) {
    const sections = navLinks.map(link => document.querySelector(link.getAttribute('href'))).filter(Boolean);
    const navObserver = new IntersectionObserver(entries => {
      entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        navLinks.forEach(link => {
          const active = link.getAttribute('href') === '#' + entry.target.id;
          link.classList.toggle('active', active);
          if (active) link.setAttribute('aria-current', 'location');
          else link.removeAttribute('aria-current');
        });
      });
    }, { rootMargin: '-18% 0px -68% 0px', threshold: 0 });
    sections.forEach(section => navObserver.observe(section));
  }
  const dashboard = document.getElementById('dashboard');
  if (dashboard) new MutationObserver(() => {
    if (!dashboard.hidden) reveal();
  }).observe(dashboard, { attributes: true, attributeFilter: ['hidden'] });
  reveal();
})();
