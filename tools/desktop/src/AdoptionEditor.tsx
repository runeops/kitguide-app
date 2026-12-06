import {useEffect,useRef} from 'react';
import {request} from './api';
import '../../gui/adoption-editor.js';

export default function AdoptionEditor({onAdopted}:{onAdopted:()=>void}) {
  const host=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const element=document.createElement('addon-adoption-editor') as HTMLElement & {transport:(action:string,payload:any)=>Promise<any>};
    host.current?.append(element);
    element.transport=(action,payload)=> action==='discover-existing' ? request('discover_existing') : action==='adoption-preview' ? request('adoption_plan',payload) : request('apply',{plan_id:payload.plan});
    element.addEventListener('adopted',onAdopted);
    return ()=>element.remove();
  },[]);
  return <div ref={host}/>;
}
