from datetime import datetime
from typing import Dict, Any, List

def tratar_abandonos_por_tempo(api_response: Dict[str, Any]) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = api_response.get("rows", [])

    count_menos_30s = 0
    count_menos_45s = 0
    count_mais_45s = 0
    
    abandonos_por_fila = {}
    rows_tratadas = []

    for row in rows:
        # Verifica se é chamada abandonada mesmo
        # Em alguns endpoints do XCally, queuecallerabandon pode vir True ou 1
        # Se for None ou False, ignoramos (ou mantemos na lista geral? 
        # O nome da rota é report-abandoned, então deve ser só abandonada)
        if not row.get("queuecallerabandon"):
            continue

        join_at = row.get("queuecallerjoinAt")
        leave_at = row.get("queuecallerleaveAt")

        if not join_at or not leave_at:
            continue

        try:
            join_dt = datetime.fromisoformat(join_at.replace("Z", "+00:00"))
            leave_dt = datetime.fromisoformat(leave_at.replace("Z", "+00:00"))
            tempo = (leave_dt - join_dt).total_seconds()
        except Exception:
            tempo = 0 # Fallback

        row_com_tempo = dict(row)
        row_com_tempo["tempo_espera_segundos"] = int(tempo)
        rows_tratadas.append(row_com_tempo)

        # Contagem por tempo
        if tempo < 30:
            count_menos_30s += 1
        elif tempo < 45:
            count_menos_45s += 1
        else:
            count_mais_45s += 1
            
        # Contagem por Fila
        # O nome da fila geralmente vem no campo 'queue'
        nome_fila = row.get("queue", "Desconhecida")
        if nome_fila in abandonos_por_fila:
            abandonos_por_fila[nome_fila] += 1
        else:
            abandonos_por_fila[nome_fila] = 1

    return {
        "count": len(rows_tratadas),
        "rows": rows_tratadas,
        "abandonos_menos_30s": count_menos_30s,
        "abandonos_menos_45s": count_menos_45s,
        "abandonos_mais_45s": count_mais_45s,
        "abandonos_por_fila": abandonos_por_fila
    }
