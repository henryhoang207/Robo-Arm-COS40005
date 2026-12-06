import sys,json,asyncio,pathlib,time,base64,math
R='/mnt/d/so101proja/Robo-Arm-COS40005/'
sys.path[:0]=[R+'robo-arm-app-main/backend']
import numpy as np,mujoco
from app.settings import Settings
from app.sim_client import SimClient
from app.board_link import BoardLink,SPEED_RAD_S,DATASET_FPS
D=pathlib.Path(__file__).parent/'so'; MV=D/'moves.json'
m=mujoco.MjModel.from_xml_path(R+'so101sim/board_server/models/SO101/workspace.xml'); d=mujoco.MjData(m)
J=['shoulder_pan','shoulder_lift','elbow_flex','wrist_flex','wrist_roll','gripper']
Q=[m.jnt_qposadr[m.actuator_trnid[i][0]] for i in range(6)]; SITE=mujoco.mj_name2id(m,mujoco.mjtObj.mjOBJ_SITE,'gripperframe')
def fk(q): d.qpos[Q]=q; mujoco.mj_kinematics(m,d); return d.site_xpos[SITE].copy()
CASES=[('goc_binh_thuong','red',{}),('do_38cm','red',{'red_ball':(-.32,-.20)}),('do_44cm','red',{'red_ball':(-.42,-.13)}),('do_48cm','red',{'red_ball':(-.48,0.0)}),
('xanh_la_37cm_ben','green',{'green_ball':(-.10,-.36)}),('xanh_duong_44cm','blue',{'blue_ball':(-.43,.08)}),('vang_39cm_ben','yellow',{'yellow_ball':(.02,-.38)})]
async def main():
    s=Settings(_env_file=None,sim_link='real',board_link='real',sim_url='http://127.0.0.1:9000',board_url='http://127.0.0.1:8767',sim_randomize=False)
    sim=SimClient(s); link=BoardLink(s,sim); raw=[]
    post=link._http.post
    async def rec(p,json=None):
        r=await post(p,json=json)
        if r.status_code==200: raw.append((json['joint_positions_rad'],r.json()['actions_rad']))
        return r
    link._http.post=rec
    for k,(tag,color,mv) in enumerate(CASES):
        MV.write_text(json.dumps(mv)); raw.clear()
        await sim.reset(7,9000+k,color+'_ball'); await asyncio.sleep(2)
        st=await sim.get_state(); lim=np.array(st.raw['joint_limits'])
        obs=await sim.get_observation(); (D/f'{tag}_start.jpg').write_bytes(base64.b64decode(obs['images']['overhead']))
        ev=(await sim._get_json('/api/evaluation')); tgt=np.array(ev['objects'][color+'_ball'])
        await link.send_prompt(9000+k,'x',f'pick the {color} cube and put it in the box',7)
        t=time.time(); minmeas=9; snap=0
        while time.time()-t<110:
            st=await sim.get_state(); p=fk(st.joint_positions); dist=float(np.linalg.norm(p-tgt)); 
            if dist<minmeas:
                minmeas=dist; obs=await sim.get_observation()
                if obs: (D/f'{tag}_near.jpg').write_bytes(base64.b64decode(obs['images']['overhead']))
            if st.episode_status in('SUCCESS','FAILURE','ABORTED'): break
            if link._loop_task and link._loop_task.done(): break
            await asyncio.sleep(.2)
        ep=(await sim._get_json('/api/evaluation'))['episode']; obs=await sim.get_observation()
        if obs: (D/f'{tag}_end.jpg').write_bytes(base64.b64decode(obs['images']['overhead']))
        link.cancel(); await sim.stop(); await sim.release_hold()
        A=np.concatenate([np.array(a) for _,a in raw]); reach=[fk(q) for q in A]
        over=np.maximum(lim[:,0]-A,A-lim[:,1]); bad=over>1e-3
        sp=[]
        for q0,a in raw: x=np.vstack([q0,a]); sp.append(np.abs(np.diff(x,axis=0))*DATASET_FPS/np.array(SPEED_RAD_S))
        sp=np.concatenate(sp); below=min(p[2] for p in reach)
        print('RESULT',json.dumps(dict(tag=tag,dist_cm=round(100*float(np.linalg.norm(tgt[:2])),1),result=ep['status'],reason=ep['reason'],s=ep['elapsed_sim_s'],grasped=ep['grasped'],chunks=len(raw),points=len(A),
          over_limit_points=int(bad.any(1).sum()),over_joint={J[i]:[int(bad[:,i].sum()),round(math.degrees(float(over[:,i].max())),1)] for i in range(6) if bad[:,i].any()},
          over_speed_points=int((sp>1).any(1).sum()),max_speed_ratio=round(float(sp.max()),2),cmd_reach_cm=round(100*max(float(np.linalg.norm(p[:2])) for p in reach),1),cmd_min_z_cm=round(100*float(below),1),
          cmd_closest_cm=round(100*min(float(np.linalg.norm(p-tgt)) for p in reach),1),meas_closest_cm=round(100*minmeas,1))),flush=True)
    await link.aclose(); await sim.aclose(); print('DONE')
asyncio.run(main())
