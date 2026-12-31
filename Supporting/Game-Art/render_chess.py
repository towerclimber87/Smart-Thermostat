import bpy, math, os
from mathutils import Vector
from math import sin, cos, pi
out=os.environ.get('CHESS_OUT', os.getcwd())
bpy.ops.object.select_all(action='SELECT'); bpy.ops.object.delete(use_global=False)
scene=bpy.context.scene
scene.render.engine='CYCLES'; scene.cycles.samples=24; scene.cycles.use_denoising=False
scene.render.resolution_x=180; scene.render.resolution_y=180; scene.render.resolution_percentage=100
scene.render.film_transparent=True; scene.render.image_settings.file_format='PNG';scene.render.image_settings.color_mode='RGBA'
scene.world.color=(.19,.19,.19)
scene.view_settings.view_transform='AgX'
def aim(o,p): o.rotation_euler=(Vector(p)-o.location).to_track_quat('-Z','Y').to_euler()
bpy.ops.object.camera_add(location=(3,-6,4.2));camera=bpy.context.object; aim(camera,(0,0,.77)); camera.data.type='ORTHO';camera.data.ortho_scale=2.22;scene.camera=camera
for pos,energy,size in [((-3,-4,6),500,4),((4,-1,4),250,3),((1,4,5),450,2.5)]:
 bpy.ops.object.light_add(type='AREA',location=pos); o=bpy.context.object;o.data.energy=energy;o.data.shape='DISK';o.data.size=size;aim(o,(0,0,1))
def mat(name,c):
 m=bpy.data.materials.new(name);m.use_nodes=True; n=m.node_tree.nodes; b=n.get('Principled BSDF');b.inputs['Base Color'].default_value=(*c,1);b.inputs['Roughness'].default_value=.26
 noise=n.new('ShaderNodeTexNoise');noise.inputs['Scale'].default_value=7;noise.inputs['Detail'].default_value=2
 ramp=n.new('ShaderNodeValToRGB');ramp.color_ramp.elements[0].color=(*(x*.68 for x in c),1);ramp.color_ramp.elements[1].color=(*(min(1,x*1.18) for x in c),1)
 m.node_tree.links.new(noise.outputs['Fac'],ramp.inputs[0]);m.node_tree.links.new(ramp.outputs[0],b.inputs['Base Color']);return m
mats=[mat('Ivory maple',(.82,.58,.32)),mat('Ebony',(.045,.028,.019))]
objects=[]
def finish(o,m):
 o.data.materials.append(m); objects.append(o)
 for p in o.data.polygons:p.use_smooth=True
 return o
def lathe(profile,m):
 N=64;v=[(r*cos(i*2*pi/N),r*sin(i*2*pi/N),z) for z,r in profile for i in range(N)]
 f=[(j*N+i,j*N+(i+1)%N,(j+1)*N+(i+1)%N,(j+1)*N+i) for j in range(len(profile)-1) for i in range(N)]
 f += [tuple(reversed(range(N))),tuple((len(profile)-1)*N+i for i in range(N))]
 mesh=bpy.data.meshes.new('Turned profile');mesh.from_pydata(v,[],f);mesh.update();o=bpy.data.objects.new('Turned wood',mesh);scene.collection.objects.link(o);return finish(o,m)
def ball(z,r,m,scale=(1,1,1)):
 bpy.ops.mesh.primitive_uv_sphere_add(segments=32,ring_count=16,radius=r,location=(0,0,z));o=bpy.context.object;o.scale=scale;return finish(o,m)
def box(loc,scale,m):
 bpy.ops.mesh.primitive_cube_add(size=1,location=loc);o=bpy.context.object;o.dimensions=scale;bpy.ops.object.transform_apply(location=False,rotation=False,scale=True);mod=o.modifiers.new('Soft edges','BEVEL');mod.width=.025;mod.segments=3;o.modifiers.new('Normals','WEIGHTED_NORMAL');return finish(o,m)
base=[(0,.36),(.04,.4),(.09,.4),(.13,.36),(.17,.35),(.22,.30),(.27,.26),(.31,.25)]
def knight(m):
 # Extruded beveled horse-head profile, facing left.
 pts=[(-.24,.40),(.25,.40),(.23,.62),(.18,.80),(.15,1.04),(.10,1.30),(.02,1.43),(-.03,1.62),(-.14,1.52),(-.21,1.39),(-.38,1.27),(-.47,1.11),(-.43,1.02),(-.31,1.02),(-.16,1.15),(-.06,1.12),(-.11,.87),(-.24,.65)]
 v=[(x,y,z) for y in (-.16,.16) for x,z in pts];n=len(pts);f=[tuple(range(n)),tuple(reversed(range(n,n*2)))]+[(i,(i+1)%n,(i+1)%n+n,i+n) for i in range(n)]
 mesh=bpy.data.meshes.new('Knight carving');mesh.from_pydata(v,[],f);mesh.update();o=bpy.data.objects.new('Knight',mesh);scene.collection.objects.link(o);o.rotation_euler.z=.35;mod=o.modifiers.new('Carved edges','BEVEL');mod.width=.065;mod.segments=4;o.modifiers.new('Normals','WEIGHTED_NORMAL');finish(o,m)
def piece(p,m):
 h={'p':.77,'n':1.0,'b':1.10,'r':.92,'q':1.22,'k':1.23}[p]
 if p=='n':lathe(base+[(.37,.27),(.43,.29),(.48,.24)],m);knight(m);return
 prof=base+[(.36,.20),(.47,.17),(.65*h,.16),(.82*h,.18),(.93*h,.23),(h,.28),(h+.05,.28),(h+.09,.22)]
 if p=='r':
  lathe(base+[(.38,.25),(.47,.24),(.88,.23),(.98,.30),(1.12,.30),(1.12,.22),(1.02,.22)],m)
  for i in range(6):
   a=i*pi/3;o=box((.245*cos(a),.245*sin(a),1.19),(.20,.19,.19),m);o.rotation_euler.z=a
 elif p=='p':lathe(prof,m);ball(h+.25,.20,m)
 elif p=='b':lathe(prof,m);ball(h+.27,.23,m,(.85,.85,1.35));ball(h+.60,.07,m)
 elif p=='q':
  lathe(prof+[(h+.20,.25),(h+.32,.34),(h+.35,.32),(h+.36,.20)],m)
  for i in range(7):
   a=i*2*pi/7;bpy.ops.mesh.primitive_uv_sphere_add(segments=16,ring_count=8,radius=.075,location=(.27*cos(a),.27*sin(a),h+.38));finish(bpy.context.object,m)
  ball(h+.40,.13,m)
 else:
  lathe(prof+[(h+.21,.27),(h+.30,.18),(h+.35,.10)],m);box((0,0,h+.48),(.13,.13,.33),m);box((0,0,h+.54),(.38,.12,.11),m)
for color,m in zip('wb',mats):
 for p in 'pnbrqk':
  piece(p,m);scene.render.filepath=os.path.join(out,color+p+'.png');bpy.ops.render.render(write_still=True)
  for o in objects:bpy.data.objects.remove(o,do_unlink=True)
  objects.clear()
