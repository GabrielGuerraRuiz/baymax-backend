import pytest
from datetime import date, datetime, time, timedelta
from uuid import uuid4
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.usuario import Usuario, Doctor, Paciente, RolUsuario, VinculoTutor
from app.models.cita import Disponibilidad, Cita, EstadoCita
from app.models.clinico import TomaMedicamento
from app.schemas.cita import AgendarCitaRequest
from app.schemas.clinico import EmitirRecetaRequest, MedicamentoItemCreate
from app.services.cita_service import CitaService
from app.services.clinico_service import ClinicoService


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def proximo_lunes() -> date:
    hoy = date.today()
    return hoy + timedelta(days=(7 - hoy.weekday()) % 7 or 7)


@pytest.fixture
def escenario_base(db):
    doc_user = Usuario(
        id=uuid4(),
        correo="doctor@baymax.com",
        contrasena_hash="hash",
        nombre="Dr. Alejandro Ramos",
        rol=RolUsuario.DOCTOR,
    )
    pac_user = Usuario(
        id=uuid4(),
        correo="ana@baymax.com",
        contrasena_hash="hash",
        nombre="Ana Pérez",
        rol=RolUsuario.PACIENTE,
    )
    tutor_user = Usuario(
        id=uuid4(),
        correo="tutor@baymax.com",
        contrasena_hash="hash",
        nombre="Carlos Pérez",
        rol=RolUsuario.TUTOR,
    )
    db.add_all([doc_user, pac_user, tutor_user])
    db.flush()

    doctor = Doctor(usuario_id=doc_user.id, cedula="8492015", especialidad="Medicina General")
    paciente = Paciente(id=uuid4(), nombre="Ana Pérez", fecha_nacimiento=date(2005, 8, 27), usuario_id=pac_user.id)
    otro_paciente = Paciente(id=uuid4(), nombre="Carlos Gómez", fecha_nacimiento=date(1998, 5, 10))
    db.add_all([doctor, paciente, otro_paciente])
    db.flush()

    lunes = proximo_lunes()
    bloque = Disponibilidad(
        doctor_id=doc_user.id,
        dia_semana=lunes.weekday(),
        hora_inicio=time(9, 0),
        hora_fin=time(14, 0),
        duracion_cita_min=30,
    )
    db.add(bloque)
    db.commit()

    return {
        "doc_user": doc_user,
        "doctor": doctor,
        "pac_user": pac_user,
        "paciente": paciente,
        "otro_paciente": otro_paciente,
        "tutor_user": tutor_user,
        "lunes": lunes,
    }


def test_bloque_9_a_14_cada_30_genera_10_horarios(db, escenario_base):
    libres = CitaService.calcular_horarios_libres(
        db, escenario_base["doctor"].usuario_id, escenario_base["lunes"]
    )
    assert len(libres) == 10 and libres[0] == "09:00" and libres[-1] == "13:30"


def test_cita_cancelada_libera_horario(db, escenario_base):
    fecha_10h = datetime.combine(escenario_base["lunes"], time(10, 0))
    cita = Cita(
        doctor_id=escenario_base["doc_user"].id,
        paciente_id=escenario_base["paciente"].id,
        agendada_por=escenario_base["pac_user"].id,
        fecha_hora=fecha_10h,
        estado=EstadoCita.CANCELADA,
    )
    db.add(cita)
    db.commit()

    libres = CitaService.calcular_horarios_libres(
        db, escenario_base["doctor"].usuario_id, escenario_base["lunes"]
    )
    assert "10:00" in libres


def test_traslape_paciente_rn21(db, escenario_base):
    fecha_10h = datetime.combine(escenario_base["lunes"], time(10, 0))
    otro_doc_id = uuid4()
    cita_otro = Cita(
        doctor_id=otro_doc_id,
        paciente_id=escenario_base["paciente"].id,
        agendada_por=escenario_base["pac_user"].id,
        fecha_hora=fecha_10h,
        estado=EstadoCita.CONFIRMADA,
    )
    db.add(cita_otro)
    db.commit()

    libres = CitaService.calcular_horarios_libres(
        db,
        escenario_base["doctor"].usuario_id,
        escenario_base["lunes"],
        escenario_base["paciente"].id,
    )
    assert "10:00" not in libres


def test_paciente_no_agenda_para_otro(db, escenario_base):
    datos = AgendarCitaRequest(
        doctor_id=escenario_base["doc_user"].id,
        paciente_id=escenario_base["otro_paciente"].id,
        fecha_hora=datetime.combine(escenario_base["lunes"], time(11, 0)),
        motivo="Consulta externa",
    )
    with pytest.raises(HTTPException) as e:
        CitaService.agendar_cita(db, escenario_base["pac_user"], datos)
    assert e.value.status_code == 403


def test_tutor_sin_vinculo_403(db, escenario_base):
    datos = AgendarCitaRequest(
        doctor_id=escenario_base["doc_user"].id,
        paciente_id=escenario_base["otro_paciente"].id,
        fecha_hora=datetime.combine(escenario_base["lunes"], time(11, 30)),
        motivo="Control general",
    )
    with pytest.raises(HTTPException) as e:
        CitaService.agendar_cita(db, escenario_base["tutor_user"], datos)
    assert e.value.status_code == 403


def test_amoxicilina_8h_5dias_genera_15_tomas(db, escenario_base):
    cita = Cita(
        doctor_id=escenario_base["doc_user"].id,
        paciente_id=escenario_base["paciente"].id,
        agendada_por=escenario_base["pac_user"].id,
        fecha_hora=datetime.combine(escenario_base["lunes"], time(9, 0)),
        estado=EstadoCita.CONFIRMADA,
    )
    db.add(cita)
    db.commit()

    req = EmitirRecetaRequest(
        cita_id=cita.id,
        diagnostico="Faringitis aguda",
        medicamentos=[
            MedicamentoItemCreate(
                nombre_medicamento="Amoxicilina 500mg",
                dosis="1 cápsula",
                frecuencia_horas=8,
                duracion_dias=5,
            )
        ],
    )
    ClinicoService.emitir_receta(db, escenario_base["doc_user"].id, req)
    assert db.query(TomaMedicamento).count() == 15