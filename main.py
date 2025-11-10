#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
from typing import List, Optional, Union

import pymysql
from pymysql.cursors import DictCursor
from fastapi import FastAPI, Query
from pydantic import BaseModel
from dotenv import load_dotenv

import json, re
from datetime import datetime, timedelta
from fastapi import HTTPException
from pydantic import BaseModel

from fastapi import HTTPException
from pydantic import BaseModel, field_validator

# ---- Carga .env ----
load_dotenv()
DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.getenv("DB_USER", "root")
DB_PASS = os.getenv("DB_PASS", "")
DB_NAME = os.getenv("DB_NAME", "soporte_sistemas")

def get_conn():
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASS,
        database=DB_NAME,
        cursorclass=DictCursor,
        autocommit=True,
        charset="utf8mb4",
    )

class Equipo(BaseModel):
    id_tensor: str
    descripcion: Optional[str] = None

app = FastAPI(title="Equipos Tensor API")

@app.get("/equipos_tensor", response_model=Union[List[str], List[Equipo]])
def listar_equipos(
    estado: int = Query(1, description="0 -> solo estado=0, 1 -> solo estado=1 (por defecto), 2 -> todos"),
    descripcion: int = Query(0, description="0 -> no incluye descripcion (por defecto), 1 -> incluye descripcion"),
):
    """
    Devuelve por defecto solo los id_tensor con estado=1.
    - estado=0 -> solo estado=0
    - estado=1 -> solo estado=1
    - estado=2 -> todos
    - descripcion=1 -> agrega el campo descripcion
    """
    columnas = ["id_tensor"]
    if descripcion == 1:
        columnas.append("descripcion")

    where_sql = ""
    params: tuple = ()
    if estado in (0, 1):
        where_sql = "WHERE estado = %s"
        params = (estado,)

    sql = f"SELECT {', '.join(columnas)} FROM equipos_tensor {where_sql} ORDER BY id_tensor ASC"

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    if descripcion == 0:
        # Solo ids
        return [r["id_tensor"] for r in rows]
    else:
        # Objetos con id_tensor y descripcion
        return [Equipo(**r) for r in rows]

##cambiar estado de un equipo

class CambioEstadoReq(BaseModel):
    id_tensor: str
    estado: int

    @field_validator("estado")
    def validar_estado(cls, v):
        if v not in (0, 1):
            raise ValueError("estado debe ser 0 o 1")
        return v

@app.post("/equipos_tensor/cambiar_estado")
def cambiar_estado(payload: CambioEstadoReq):
    sql = """
        UPDATE equipos_tensor
        SET estado = %s,
            fecha_cambio = NOW()
        WHERE id_tensor = %s
        LIMIT 1
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (payload.estado, payload.id_tensor))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="id_tensor no encontrado")
    return {
        "ok": True,
        "id_tensor": payload.id_tensor,
        "nuevo_estado": payload.estado,
        "fecha_cambio": "NOW() (hora servidor)"
    }

##hora del ultimo log segun id_tensor


class LogServicioResp(BaseModel):
    id: int
    equipo: str
    mensaje: str
    hora_local: datetime
    estado_log: bool
    estado_equipo: bool

_pct_key = re.compile(r"pct", re.IGNORECASE)
_pct_num = re.compile(r"(\d+(?:\.\d+)?)%")

def _any_pct_over_80(payload) -> bool:
    """
    Recorre recursivamente dict/list y devuelve True si encuentra
    algún porcentaje > 80. Detecta:
      - claves que contengan 'pct' con valores numéricos
      - strings con '85%' etc.
      - valores numéricos 0..100 en claves conocidas
    """
    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                # strings '85%'
                if isinstance(v, str):
                    m = _pct_num.search(v)
                    if m:
                        try:
                            if float(m.group(1)) > 80:
                                return True
                        except ValueError:
                            pass
                # claves *_pct con número
                if _pct_key.search(str(k)):
                    if isinstance(v, (int, float)) and 0 <= v <= 100 and v > 80:
                        return True
                    # también strings numéricas
                    if isinstance(v, str):
                        try:
                            if float(v) > 80:
                                return True
                        except ValueError:
                            pass
                # seguir recorriendo
                if walk(v):
                    return True
        elif isinstance(x, list):
            for it in x:
                if walk(it):
                    return True
        elif isinstance(x, (int, float)) and x > 80 and x <= 100:
            # fallback por si viene una lista simple de porcentajes
            return True
        return False
    return walk(payload)

@app.get("/log_servicios/ultimo/{id_tensor}", response_model=LogServicioResp)
def obtener_ultimo_log(id_tensor: str):
    sql = """
        SELECT id, equipo, mensaje, hora_local
        FROM log_servicios
        WHERE equipo = %s
        ORDER BY hora_local DESC, id DESC
        LIMIT 1
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (id_tensor,))
            row = cur.fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Sin registros para ese id_tensor")

    # --- estado_log: >10 min de antigüedad ---
    ahora = datetime.now()
    estado_log = (ahora - row["hora_local"]) > timedelta(minutes=10)

    # --- estado_equipo: algún porcentaje > 80% en 'mensaje' ---
    estado_equipo = False
    msg = row.get("mensaje", "")
    try:
        payload = json.loads(msg)
        estado_equipo = _any_pct_over_80(payload)
    except Exception:
        # fallback rápido: buscar '85%' en texto
        for m in _pct_num.findall(msg):
            try:
                if float(m) > 80:
                    estado_equipo = True
                    break
            except ValueError:
                pass

    return {
        "id": row["id"],
        "equipo": row["equipo"],
        "mensaje": row["mensaje"],
        "hora_local": row["hora_local"],
        "estado_log": estado_log,
        "estado_equipo": estado_equipo,
    }

# Ejecución local (opcional)
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=9020, reload=True)