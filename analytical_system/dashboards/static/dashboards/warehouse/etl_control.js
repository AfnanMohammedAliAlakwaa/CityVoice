(function(){
  'use strict';
  const root=document.getElementById('cw-etl-control');
  if(!root || !root.dataset.statusUrl)return;
  const message=document.getElementById('ce-message');
  const result=document.getElementById('ce-result');
  const next=document.getElementById('ce-next');
  const label=document.getElementById('ce-schedule-label');
  const button=document.getElementById('ce-run-button');
  const runForm=document.getElementById('ce-run-form');
  const scheduleForm=document.getElementById('ce-schedule-form');
  let timer=null,posting=false,polling=false,previousActive=null,reloading=false;
  function tell(text,error,active){message.textContent=text;message.classList.toggle('is-error',!!error);message.classList.toggle('is-active',!!active);}
  function schedulePoll(active){clearTimeout(timer);timer=setTimeout(poll,active?2000:15000);}
  function render(data){
    if(!data.available){tell(data.message||'أدوات التحديث غير متاحة حاليًا.',true,false);return;}
    const active=data.active,job=active||data.latest;
    if(button)button.disabled=!!active||posting;
    label.textContent=data.schedule.enabled?'تحديث تلقائي كل '+data.schedule.interval_minutes+' دقيقة أثناء تشغيل النظام':'التحديث التلقائي متوقف';
    next.textContent=data.schedule.enabled&&data.schedule.next_run_at?'موعد التحديث القادم: '+new Date(data.schedule.next_run_at).toLocaleTimeString('ar-YE',{hour:'2-digit',minute:'2-digit'}):'';
    if(job){
      tell(job.message,job.status==='failed',!!active);
      result.textContent=job.status==='succeeded'&&!job.no_changes?'قُرئ '+job.read+' سجلًا، وحُمّل أو حُدّث '+job.loaded+' سجلًا، ولم يُحمّل '+job.rejected+' سجلًا.':'';
      if(!active && !reloading && (previousActive===job.id || (job.run_id && job.run_id>Number(root.dataset.runId||0)) || job.id!==root.dataset.jobId)){
        reloading=true;setTimeout(function(){window.location.reload();},900);
      }
    }
    if(active)previousActive=active.id;
    schedulePoll(!!active);
  }
  async function request(url,options){
    const controller=new AbortController();const stop=setTimeout(function(){controller.abort();},12000);
    try{
      const response=await fetch(url,Object.assign({credentials:'same-origin',cache:'no-store',headers:{'X-Requested-With':'XMLHttpRequest'},signal:controller.signal},options||{}));
      if(response.redirected)throw new Error('يرجى تسجيل الدخول من جديد لمتابعة التحديث.');
      let data;try{data=await response.json();}catch(_){throw new Error('تعذّر قراءة حالة التحديث.');}
      if(!response.ok)throw new Error(data.message||'تعذّر تنفيذ الطلب أو لا تتوفر الصلاحية.');
      return data;
    }finally{clearTimeout(stop);}
  }
  async function poll(){
    if(polling||reloading)return;
    polling=true;
    try{render(await request(root.dataset.statusUrl));}
    catch(error){tell(error.name==='AbortError'?'تأخر الرد؛ ستُعاد متابعة الحالة تلقائيًا.':error.message,true,false);schedulePoll(false);}
    finally{polling=false;}
  }
  if(runForm)runForm.addEventListener('submit',async function(event){
    event.preventDefault();if(posting)return;posting=true;if(button)button.disabled=true;tell('جارٍ تسجيل طلب التحديث…',false,true);
    try{await request(runForm.action,{method:'POST',body:new FormData(runForm)});await poll();}
    catch(error){tell(error.message,true,false);if(button)button.disabled=false;}
    finally{posting=false;}
  });
  if(scheduleForm)scheduleForm.addEventListener('submit',async function(event){
    event.preventDefault();const submit=scheduleForm.querySelector('button');submit.disabled=true;
    try{await request(scheduleForm.action,{method:'POST',body:new FormData(scheduleForm)});document.getElementById('ce-options').open=false;tell('حُفظ إعداد التحديث التلقائي.',false,false);await poll();}
    catch(error){tell(error.message,true,false);}
    finally{submit.disabled=false;}
  });
  document.addEventListener('visibilitychange',function(){if(!document.hidden){clearTimeout(timer);poll();}});
  poll();
})();
