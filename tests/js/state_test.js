const f=new Function('value',require('fs').readFileSync(process.argv[2],'utf8'));
const pack=(d1,d2,R,cls,ratio)=>String(1000*d1+2000*d2+100*R+cls+10*ratio);
const cases=[
 ['1 маршрут ISP1, трафик на ISP1',pack(0,0,1,1,2),1],
 ['1b маршрут ISP1, трафик низкий на обоих (ночь)',pack(0,0,1,3,1),11],
 ['2 маршрут ISP2, трафик низкий',pack(0,0,2,3,0),2],
 ['3 маршрут ISP1, трафик только ISP2 (routing-mark)',pack(0,0,1,2,1),12],
 ['4a маршрута нет, трафик на ISP1',pack(0,0,0,1,2),21],
 ['4b маршрута нет, трафик на ISP2',pack(0,0,0,2,1),22],
 ['5 маршрута нет, трафик низкий',pack(0,0,0,3,0),0],
 ['6 маршрут ISP1, заметный на обоих, ISP2 >> ISP1',pack(0,0,1,4,1),9],
 ['6b маршрут ISP2, трафик только ISP1',pack(0,0,2,1,2),9],
 ['ISP1 недоступен, ISP2 доступен',pack(1,0,1,3,0),32],
 ['ISP2 недоступен',pack(0,1,1,1,2),31],
 ['оба недоступны',pack(1,1,0,3,0),40],
 ['маршрута нет, промежуточная зона',pack(0,0,0,0,0),8]];
let ok=true; for (const [n,v,w] of cases){ const r=f(v); console.log((r===w?'OK ':'FAIL ')+n+' -> '+r); if(r!==w) ok=false; }
process.exit(ok?0:1);
