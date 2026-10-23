"""
Função utilitária para agrupamento e listagem em tempo real de operadores.
No WFM Independente, consome diretamente os operadores sintéticos do TiDB Cloud,
fornecendo telemetria viva (Live Pulse) para /realtime, /vq, /monitor-pausas e Openchannel.
"""

import time
from datetime import datetime, timedelta
from typing import Dict, Any, List


def carregar_e_mesclar_dados_teste() -> Dict[str, Any]:
    try:
        from database.models import Funcionarios
        from sqlalchemy.orm import selectinload

        funcionarios = (
            Funcionarios.query
            .options(selectinload(Funcionarios.dimensionamentos))
            .order_by(Funcionarios.matricula)
            .all()
        )

        now = datetime.now()
        # Janela âncora de 30 minutos para que os cronômetros na tela avancem segundo a segundo sem zerar a cada polling
        anchor_30m = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)
        pulse_step = int(time.time() // 6)

        supervisores_map: Dict[str, List[Dict[str, Any]]] = {}
        rows: List[Dict[str, Any]] = []

        pause_types = ["Descanso 1 NR17", "Lanche 2 NR17", "Particular", "Descanso 3 NR17"]

        for idx, f in enumerate(funcionarios):
            status_cad = (f.status_atual or "Ativo").strip()
            is_ativo = status_cad.lower() == "ativo"

            if not is_ativo:
                online = False
                global_status = "offline"
                pause_type = None
                atividade = status_cad
                oc_cap = 4
                oc_curr = 0
                oc_pause = False
                chat_curr = 0
                pause_dt = None
                idle_dt = now
                voice_ms = 0
            else:
                # 3 operadores fixos em estouro de pausa para demonstração ao vivo no /monitor-pausas e /realtime:
                # idx == 6 (OP0007): Descanso 1 NR17 (limite 10m -> está há ~14m+)
                # idx == 14 (OP0015): Lanche 2 NR17 (limite 20m -> está há ~26m+ Crítico)
                # idx == 22 (OP0023): Particular (limite 10m -> está há ~12m+ Pausa Suspeita)
                if idx == 6:
                    online = True
                    global_status = "pause"
                    pause_type = "Descanso 1 NR17"
                    atividade = f"Pausa ({pause_type})"
                    oc_cap, oc_curr, oc_pause, chat_curr = 4, 0, True, 0
                    # Ancorado em 14m20s atrás + segundos corridos do minuto atual
                    elapsed_extra = (now.minute % 5) * 60 + now.second
                    pause_dt = now - timedelta(minutes=14, seconds=20 + (elapsed_extra % 180))
                    idle_dt = now
                    voice_ms = 0
                elif idx == 14:
                    online = True
                    global_status = "pause"
                    pause_type = "Lanche 2 NR17"
                    atividade = f"Pausa ({pause_type})"
                    oc_cap, oc_curr, oc_pause, chat_curr = 4, 0, True, 0
                    elapsed_extra = (now.minute % 5) * 60 + now.second
                    pause_dt = now - timedelta(minutes=26, seconds=10 + (elapsed_extra % 180))
                    idle_dt = now
                    voice_ms = 0
                elif idx == 22:
                    online = True
                    global_status = "pause"
                    pause_type = "Particular"
                    atividade = f"Pausa ({pause_type})"
                    oc_cap, oc_curr, oc_pause, chat_curr = 4, 0, True, 0
                    elapsed_extra = (now.minute % 5) * 60 + now.second
                    pause_dt = now - timedelta(minutes=12, seconds=45 + (elapsed_extra % 180))
                    idle_dt = now
                    voice_ms = 0
                else:
                    online = (idx % 10) != 9
                    if not online:
                        global_status = "offline"
                        pause_type = None
                        atividade = "Desconectado"
                        oc_cap, oc_curr, oc_pause, chat_curr = 4, 0, False, 0
                        pause_dt = None
                        idle_dt = now
                        voice_ms = 0
                    else:
                        # Alguns operadores alternam suavemente entre Disponível e Em Atendimento a cada 18s
                        dynamic_mod = (idx + (pulse_step // 3 if idx in (2, 11, 18, 25) else 0)) % 8
                        if dynamic_mod in (0, 1, 2, 3, 6):
                            global_status = "busy"
                            pause_type = None
                            atividade = "Em Atendimento"
                            oc_cap = 4
                            oc_curr = ((idx + pulse_step) % 3) + 1
                            oc_pause = False
                            chat_curr = (idx % 2) + 1
                            call_start = now - timedelta(minutes=(idx % 4) + 1, seconds=((idx * 13) + now.second) % 60)
                            voice_ms = int(call_start.timestamp() * 1000)
                            idle_dt = call_start
                            pause_dt = None
                        elif dynamic_mod in (4, 5):
                            global_status = "idle"
                            pause_type = None
                            atividade = "Disponível"
                            oc_cap = 4
                            oc_curr = idx % 2
                            oc_pause = False
                            chat_curr = 0
                            # idx == 4 fica com ociosidade acima de 2m30s para destacar no card de ociosidade do /realtime
                            idle_mins = 3 if idx == 4 else (idx % 2)
                            idle_dt = now - timedelta(minutes=idle_mins, seconds=((idx * 17) + now.second) % 60)
                            voice_ms = 0
                            pause_dt = None
                        else:
                            global_status = "pause"
                            pause_type = pause_types[idx % len(pause_types)]
                            atividade = f"Pausa ({pause_type})"
                            oc_cap, oc_curr, oc_pause, chat_curr = 4, 0, True, 0
                            # Pausa regular dentro do limite (4 a 7 minutos)
                            pause_dt = now - timedelta(minutes=4 + (idx % 4), seconds=((idx * 11) + now.second) % 60)
                            idle_dt = now
                            voice_ms = 0

            h_ent = f.horario_entrada.strftime("%H:%M") if f.horario_entrada else "08:00"
            h_sai = f.horario_saida.strftime("%H:%M") if f.horario_saida else "14:20"
            h_ent_full = f.horario_entrada.strftime("%H:%M:%S") if f.horario_entrada else "08:00:00"

            # Simula atraso de login em 2 operadores específicos (idx 3 e 15) para demonstrar alerta RTA
            login_delay_min = 14 if idx in (3, 15) else 0
            login_dt = now.replace(
                hour=f.horario_entrada.hour if f.horario_entrada else 8,
                minute=f.horario_entrada.minute if f.horario_entrada else 0,
                second=0,
                microsecond=0
            ) + timedelta(minutes=login_delay_min)
            if login_dt > now:
                login_dt = now - timedelta(hours=2, minutes=(idx * 3) % 45)

            dims = []
            for d in (f.dimensionamentos or []):
                dims.append({
                    "entrada_escala": d.entrada_escala.strftime("%H:%M") if d.entrada_escala else h_ent,
                    "saida_escala": d.saida_escala.strftime("%H:%M") if d.saida_escala else h_sai,
                    "pausa_1": d.pausa_1.strftime("%H:%M") if d.pausa_1 else "10:00",
                    "lanche": d.lanche.strftime("%H:%M") if d.lanche else "11:40",
                    "pausa_2": d.pausa_2.strftime("%H:%M") if d.pausa_2 else "13:10",
                    "aplicado": True
                })

            default_q = "Atendimento N1, MDS_Fila_WhatsApp"
            agent_obj = {
                "id": f.id,
                "internal": f.matricula,
                "matricula": f.matricula,
                "fullname": f.nome_completo,
                "nome_completo": f.nome_completo,
                "nome": f.nome_completo,
                "supervisor": f.supervisor or "Supervisor Roberto Alfa",
                "coordenacao": f.coordenador or "Coordenadora Camila Silva",
                "coordenador": f.coordenador or "Coordenadora Camila Silva",
                "equipe": f.equipe or f.supervisor or "Equipe Alfa",
                "celula": f.celula or "Atendimento N1",
                "canal": f.canal or "Voz Receptivo",
                "vqs": f.queue or default_q,
                "queue": f.queue or default_q,
                "funcao": f.cargo or "Operador de Atendimento",
                "cargo": f.cargo or "Operador de Atendimento",
                "horario": f"{h_ent} - {h_sai}",
                "horario_entrada": h_ent_full,
                "entrada_escala": h_ent,
                "status_cadastral": status_cad,
                "status": "Online" if online else "Offline",
                "state": "available" if global_status == "idle" else global_status,
                "online": online,
                "globalStatus": global_status,
                "pauseType": pause_type,
                "atividade_atual": atividade,
                "lastLoginAt": login_dt.isoformat(),
                "firstLoginAt": login_dt.isoformat(),
                "lastIdleAt": idle_dt.isoformat(),
                "lastPauseAt": pause_dt.isoformat() if pause_dt else None,
                "voiceStatusTime": voice_ms if global_status == "busy" else 0,
                "chatStatusTime": voice_ms if global_status == "busy" else 0,
                "openchannelCapacity": oc_cap,
                "openchannelCurrentCapacity": oc_curr,
                "openchannelPause": oc_pause,
                "chatCurrentCapacity": chat_curr,
                "dimensionamento": dims,
            }

            rows.append(agent_obj)
            sup_key = agent_obj["supervisor"]
            if sup_key not in supervisores_map:
                supervisores_map[sup_key] = []
            supervisores_map[sup_key].append(agent_obj)

        return {
            "timestamp": now.isoformat(),
            "count": len(rows),
            "rows": rows,
            "linhas": rows,
            "supervisores": supervisores_map,
        }
    except Exception as e:
        print(f"[ERRO] carregar_e_mesclar_dados_teste: {e}")
        return {
            "timestamp": datetime.now().isoformat(),
            "count": 0,
            "rows": [],
            "linhas": [],
            "supervisores": {},
        }
