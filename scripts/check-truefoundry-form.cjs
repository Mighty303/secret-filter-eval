const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.WORKBENCH_URL || 'http://127.0.0.1:8100';
(async()=>{
 const browser=await chromium.launch({headless:true});
 const results=[];
 try {
  for(const audit of [false,true]){
   const page=await browser.newPage();let submitted;
   await page.route('**/api/frameworks/truefoundry/run',async route=>{submitted=route.request().postDataJSON();await route.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:'Validation check only; no experiment started.'})});});
   await page.goto(base+'/'+(audit?'audit':'')+'?framework=truefoundry');
   await page.locator(audit?'#audit-advanced':'#live-advanced').evaluate(el=>el.open=true);
   const prefix=audit?'audit':'gateway';
   await page.waitForFunction(({prefix})=>document.getElementById(prefix+'-control-model').disabled,{prefix});
   await page.waitForTimeout(5500);
   await page.locator('#'+prefix+'-base-url').fill('https://secret-eval.truefoundry.cloud/api/llm');
   await page.locator(audit?'#audit-api-key':'#live-api-key').fill('browser-test-token');
   const validation=await page.evaluate(({prefix,audit})=>({valid:document.getElementById(audit?'audit-form':'live-form').checkValidity(),fields:['control','redact'].map(kind=>{const e=document.getElementById(prefix+'-'+kind+'-model');return {id:e.id,disabled:e.disabled,required:e.required};})}),{prefix,audit});
   if(!validation.valid||validation.fields.some(f=>!f.disabled||f.required))throw Error(JSON.stringify(validation));
   await page.locator(audit?'#run':'#run-live').click();
   await page.waitForTimeout(500);
   if(!submitted||submitted.control_model!==undefined||submitted.redact_model!==undefined)throw Error('Unexpected submitted routes '+JSON.stringify(submitted));
   results.push({page:audit?'audit':'experiments',...validation,submission_reached_backend:true,manual_route_names_omitted:true});
   await page.close();
  }
  console.log(JSON.stringify({passed:true,results},null,2));
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
