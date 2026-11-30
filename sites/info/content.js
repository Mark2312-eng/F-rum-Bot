(() => {
  const API = "https://f-rum-bot.onrender.com";
  const root = document.getElementById("main-content");
  if (!root) return;
  const page = root.dataset.contentPage;
  const node = document.getElementById("content-list");
  const el = (tag, cls, value) => { const item=document.createElement(tag); if(cls)item.className=cls; if(value!==undefined)item.textContent=String(value); return item; };
  const empty = (message, error=false) => { if(!node)return; node.replaceChildren(el("p","content-empty"+(error?" content-error":""),message)); };
  const image = (url, alt) => { if(!url)return null; const img=document.createElement("img"); img.src=url; img.alt=alt; img.loading="lazy"; img.referrerPolicy="no-referrer"; img.addEventListener("error",()=>img.remove(),{once:true}); return img; };
  const date = value => { if(!value)return ""; const parsed=new Date(value); return Number.isNaN(parsed.getTime())?"":parsed.toLocaleDateString("ru-RU"); };
  async function loadStore(){
    try {
      const response=await fetch(API+"/api/content/products");
      if(!response.ok)throw new Error("Не удалось загрузить каталог.");
      const data=await response.json(); const items=data.products||[];
      if(!items.length){empty("Каталог пока пуст. Новые предложения появятся здесь.");return;}
      node.replaceChildren(...items.map(product=>{
        const card=el("article","content-card"); const body=el("div","content-card-body");
        const img=image(product.image_url,product.title); if(img)card.append(img);
        if(product.category)body.append(el("div","content-meta",product.category.toUpperCase()));
        body.append(el("h2","",product.title),el("p","",product.description||"Описание скоро появится."));
        if(product.price_label)body.append(el("div","content-price",product.price_label));
        const orderButton=el("button","content-order-button","Оставить заявку");
        orderButton.type="button";
        const orderForm=el("form","content-order-form");
        orderForm.hidden=true;
        const contactLabel=el("label","","Ваш Telegram username");
        const contact=document.createElement("input");contact.name="telegram_username";contact.placeholder="@username";contact.autocomplete="off";contact.required=true;contact.maxLength=33;contact.pattern="@?[A-Za-z0-9_]{5,32}";
        contactLabel.append(contact);
        const noteLabel=el("label","","Комментарий (необязательно)");
        const note=document.createElement("textarea");note.name="note";note.rows=3;note.maxLength=1000;note.placeholder="Уточните детали заявки";
        noteLabel.append(note);
        const consent=el("p","content-order-note","Оплата на сайте не принимается. Username используется только для связи по этой заявке.");
        const submit=el("button","content-order-submit","Отправить заявку");submit.type="submit";
        const feedback=el("p","content-order-feedback","");feedback.setAttribute("role","status");feedback.setAttribute("aria-live","polite");
        orderForm.append(contactLabel,noteLabel,consent,submit,feedback);
        orderButton.addEventListener("click",()=>{orderForm.hidden=!orderForm.hidden;if(!orderForm.hidden)contact.focus();});
        orderForm.addEventListener("submit",async event=>{
          event.preventDefault();submit.disabled=true;feedback.textContent="Отправляем заявку…";
          try{
            const response=await fetch(API+"/api/content/orders",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({product_id:product.id,telegram_username:contact.value.trim(),note:note.value.trim()})});
            const result=await response.json().catch(()=>({}));
            if(!response.ok)throw new Error(result.error||"Не удалось отправить заявку.");
            orderForm.replaceChildren(el("p","content-order-success","Заявка №"+result.order.id+" принята. Мы свяжемся с вами в Telegram."));
          }catch(error){feedback.textContent=error.message||"Ошибка отправки.";submit.disabled=false;}
        });
        body.append(orderButton,orderForm);
        card.append(body);return card;
      }));
    } catch(error){empty(error.message||"Ошибка загрузки каталога.",true);}
  }
  async function loadArticles(){
    try {
      const response=await fetch(API+"/api/content/articles");
      if(!response.ok)throw new Error("Не удалось загрузить статьи.");
      const data=await response.json(); const items=data.articles||[];
      if(!items.length){empty("Опубликованных статей пока нет.");return;}
      node.replaceChildren(...items.map(article=>{
        const card=el("article","content-card");const link=document.createElement("a");link.href="article.html?slug="+encodeURIComponent(article.slug);
        const img=image(article.cover_url,article.title);if(img)link.append(img);
        const body=el("div","content-card-body");if(article.category)body.append(el("div","content-meta",article.category.toUpperCase()));
        body.append(el("h2","",article.title),el("p","",article.excerpt||"Открыть публикацию"),el("div","content-meta",date(article.published_at)));
        link.append(body);card.append(link);return card;
      }));
    } catch(error){empty(error.message||"Ошибка загрузки статей.",true);}
  }
  async function loadArticle(){
    const target=document.getElementById("article-content");const slug=new URLSearchParams(location.search).get("slug");
    if(!slug){target.replaceChildren(el("p","content-empty content-error","Не указан адрес статьи."));return;}
    try {
      const response=await fetch(API+"/api/content/articles/"+encodeURIComponent(slug));
      if(!response.ok)throw new Error(response.status===404?"Статья не найдена.":"Не удалось загрузить статью.");
      const data=await response.json();const article=data.article;
      target.replaceChildren();
      if(article.category)target.append(el("div","content-meta",article.category.toUpperCase()));
      target.append(el("h1","",article.title),el("p","content-meta",date(article.published_at)));
      const img=image(article.cover_url,article.title);if(img){img.className="article-cover";target.append(img);}
      target.append(el("p","article-body",article.body));
    } catch(error){target.replaceChildren(el("p","content-empty content-error",error.message||"Ошибка загрузки статьи."));}
  }
  if(page==="store")loadStore();else if(page==="articles")loadArticles();else if(page==="article")loadArticle();
})();