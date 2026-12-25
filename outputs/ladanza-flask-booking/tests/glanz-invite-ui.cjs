const fs=require('node:fs'),assert=require('node:assert/strict'),{JSDOM}=require('jsdom');
const read=name=>fs.readFileSync(new URL('../glanz_booking/'+name,`file://${__filename}`),'utf8');
const settle=async()=>{for(let i=0;i<5;i++)await new Promise(setImmediate);};
(async()=>{
 const calls=[];
 const dom=new JSDOM(read('staff-start.html'),{url:'https://booking.test/glanz/staff/start#test-token',runScripts:'dangerously',beforeParse(w){w.fetch=async(url,opts)=>{calls.push({url,body:JSON.parse(opts.body)});return {ok:true,json:async()=>url.endsWith('/inspect')?{name:'テスト担当',username:'test-staff'}:{ok:true}};};}});
 const w=dom.window,d=w.document;w.eval(read('staff-start.js'));await settle();
 assert.equal(w.location.hash,'');assert.equal(d.querySelector('#invite-form').hidden,false);assert.equal(d.querySelector('#invite-username').value,'test-staff');
 d.querySelector('#invite-password').value='test-new-password';d.querySelector('#invite-confirm').value='different-password';d.querySelector('#invite-save').click();await settle();assert.equal(calls.length,1);assert(d.querySelector('#invite-message').textContent.includes('一致'));
 d.querySelector('#invite-show').click();assert.equal(d.querySelector('#invite-password').type,'text');assert.equal(d.querySelector('#invite-confirm').type,'text');
 d.querySelector('#invite-confirm').value='test-new-password';d.querySelector('#invite-save').click();d.querySelector('#invite-save').click();await settle();
 assert.equal(calls.length,2);assert.equal(calls[1].body.token,'test-token');assert.equal(calls[1].body.password,'test-new-password');assert(d.querySelector('#invite-form').hidden);assert.equal(d.querySelector('#invite-password').value,'');assert.equal(d.querySelector('#invite-password').type,'password');assert(d.querySelector('#invite-message').textContent.includes('完了'));dom.window.close();
 console.log('Glanz invitation UI: confirmation, visibility, token cleanup and single submission passed');
})().catch(e=>{console.error(e);process.exit(1);});
