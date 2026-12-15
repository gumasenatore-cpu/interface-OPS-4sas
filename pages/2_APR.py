import os
import re
import json
import copy
import datetime
import pandas as pd
import streamlit as st
from supabase import create_client, Client
from auth import require_user, render_user_menu
from gerador_pdf import criar_pdf_apr

current_user = require_user()
render_user_menu(current_user)

SENSORES_DISPONIVEIS = [
    "SBES",
    "MBES",
    "SSS",
    "MAG",
    "SBP",
    "Sísmica Monocanal",
    "Sísmica Multicanal",
    "Vibro Core",
    "Jet Probe",
]


# --- CONEXÃO SUPABASE (BLINDADA) ---
def get_supabase_client() -> Client | None:
    """Inicializa o cliente Supabase via st.secrets/env e anexa o JWT da sessão autenticada."""
    try:
        url = None
        key = None

        if "SUPABASE_URL" in st.secrets and "SUPABASE_KEY" in st.secrets:
            url = st.secrets["SUPABASE_URL"]
            key = st.secrets["SUPABASE_KEY"]
        elif "supabase" in st.secrets:
            url = st.secrets["supabase"].get("url")
            key = st.secrets["supabase"].get("key")
        else:
            url = os.getenv("SUPABASE_URL")
            key = os.getenv("SUPABASE_KEY")

        if not url or not key:
            return None

        client = create_client(str(url).strip(), str(key).strip())

        token = None
        for candidate_key in ("access_token", "sb_access_token", "token"):
            if st.session_state.get(candidate_key):
                token = st.session_state.get(candidate_key)
                break

        if not token:
            session_obj = st.session_state.get("session") or st.session_state.get("sb_session")
            if isinstance(session_obj, dict):
                token = session_obj.get("access_token")
            elif hasattr(session_obj, "access_token"):
                token = session_obj.access_token

        if token:
            client.postgrest.auth(str(token))

        return client
    except Exception:
        return None


def obter_identificacao_usuario(user_obj, fallback_colaborador: str) -> str:
    """Extrai identificador do usuário autenticado para trilha de auditoria."""
    if isinstance(user_obj, dict):
        return (
            user_obj.get("email")
            or user_obj.get("name")
            or fallback_colaborador.strip()
            or "Usuário 4SAS"
        )
    if hasattr(user_obj, "email") and user_obj.email:
        return str(user_obj.email)
    return fallback_colaborador.strip() or "Usuário 4SAS"


# --- CARREGAMENTO DE DADOS ---
@st.cache_data
def load_data() -> list[dict]:
    """Carrega a base estática oficial de riscos da 4SAS."""
    with open("riscos_db_clean.json", "r", encoding="utf-8") as f:
        return json.load(f)


@st.cache_data(ttl=60, show_spinner=False)
def load_custom_riscos() -> list[dict]:
    """Busca riscos customizados no Supabase em ordem cronológica de criação."""
    supabase = get_supabase_client()
    if supabase is None:
        return []
    try:
        response = (
            supabase.table("apr_riscos_customizados")
            .select("*")
            .order("id", desc=False)
            .execute()
        )
        return response.data or []
    except Exception:
        return []


@st.cache_data(ttl=60, show_spinner=False)
def load_apr_documentos() -> list[dict]:
    """Busca as APRs salvas no Supabase ordenadas pela atualização mais recente."""
    supabase = get_supabase_client()
    if supabase is None:
        return []
    try:
        response = (
            supabase.table("apr_documentos")
            .select("*")
            .order("updated_at", desc=True)
            .execute()
        )
        return response.data or []
    except Exception:
        return []


# --- MATRIZ DE RISCO E ORDENAÇÃO POR DISCIPLINA ---
def construir_mapa_niveis(riscos_base: list[dict]) -> tuple[dict[tuple[int, int], int | str], bool]:
    """Extrai de riscos_db_clean.json o mapeamento exato (severidade, probabilidade) -> nivel."""
    mapa: dict[tuple[int, int], int | str] = {}
    formato_inteiro = True

    for item in riscos_base:
        for bloco in ("risco_inicial", "risco_residual"):
            dados = item.get(bloco, {})
            sev = dados.get("severidade")
            prob = dados.get("probabilidade")
            nivel = dados.get("nivel")
            if sev is not None and prob is not None and nivel is not None:
                mapa[(int(sev), int(prob))] = nivel
                if not isinstance(nivel, int):
                    formato_inteiro = False

    return mapa, formato_inteiro


def calcular_nivel_risco(
    severidade: int,
    probabilidade: int,
    mapa_niveis: dict[tuple[int, int], int | str],
    formato_inteiro: bool,
) -> int | str:
    """Retorna o nível exato conforme a matriz do JSON original."""
    chave = (int(severidade), int(probabilidade))
    if chave in mapa_niveis:
        return mapa_niveis[chave]

    produto = int(severidade) * int(probabilidade)
    if formato_inteiro:
        return produto
    if produto <= 4:
        return "Baixo"
    if produto <= 9:
        return "Médio"
    if produto <= 16:
        return "Alto"
    return "Crítico"


def gerar_proximo_id_fase(riscos_existentes: list[dict], fase: str) -> str:
    """Calcula o próximo código sequencial da disciplina (ex.: 1.2 -> 1.3)."""
    itens_fase = [r for r in riscos_existentes if str(r.get("categoria_fase", "")).strip() == fase]
    prefixo_detectado = None
    maior_subindice = 0
    largura_zeros = 0

    for item in itens_fase:
        id_str = str(item.get("id", "")).strip()
        match = re.match(r"^(.+)\.(\d+)$", id_str)
        if match:
            prefixo, sub_str = match.group(1), match.group(2)
            sub_num = int(sub_str)
            if prefixo_detectado is None:
                prefixo_detectado = prefixo
            if sub_num > maior_subindice:
                maior_subindice = sub_num
            if len(sub_str) > 1 and sub_str.startswith("0"):
                largura_zeros = max(largura_zeros, len(sub_str))

    if prefixo_detectado is not None:
        proximo_num = maior_subindice + 1
        sub_formatado = str(proximo_num).zfill(largura_zeros) if largura_zeros else str(proximo_num)
        return f"{prefixo_detectado}.{sub_formatado}"

    match_fase = re.match(r"^(\d+)", fase)
    if match_fase:
        return f"{match_fase.group(1)}.{len(itens_fase) + 1}"

    fases_unicas = list(dict.fromkeys(str(r.get("categoria_fase", "")).strip() for r in riscos_existentes))
    indice_fase = (fases_unicas.index(fase) + 1) if fase in fases_unicas else (len(fases_unicas) + 1)
    return f"{indice_fase}.{len(itens_fase) + 1}"


def integrar_riscos_ordenados(
    riscos_base: list[dict],
    registros_supabase: list[dict],
    mapa_niveis: dict[tuple[int, int], int | str],
    formato_inteiro: bool,
) -> list[dict]:
    """Insere cada risco customizado imediatamente após o último risco da respectiva disciplina."""
    lista_unificada = list(riscos_base)

    for row in registros_supabase:
        try:
            fase = str(row["categoria_fase"]).strip()
            sev_ini = int(row["sev_inicial"])
            prob_ini = int(row["prob_inicial"])
            sev_res = int(row["sev_residual"])
            prob_res = int(row["prob_residual"])

            novo_id = gerar_proximo_id_fase(lista_unificada, fase)
            nivel_ini = calcular_nivel_risco(sev_ini, prob_ini, mapa_niveis, formato_inteiro)
            nivel_res = calcular_nivel_risco(sev_res, prob_res, mapa_niveis, formato_inteiro)

            item_adaptado = {
                "id": novo_id,
                "categoria_fase": fase,
                "tarefa": str(row["tarefa"]).strip(),
                "perigo": str(row["perigo"]).strip(),
                "consequencias": str(row["consequencias"]).strip(),
                "sensores_aplicaveis": row.get("sensores_aplicaveis") or ["Geral"],
                "risco_inicial": {
                    "severidade": sev_ini,
                    "probabilidade": prob_ini,
                    "nivel": nivel_ini,
                },
                "mitigacao": {
                    "medidas_padrao": str(row["medidas_padrao"]).strip(),
                    "controle_adicional": "N/A",
                },
                "risco_residual": {
                    "severidade": sev_res,
                    "probabilidade": prob_res,
                    "nivel": nivel_res,
                },
            }

            ultimo_indice_fase = None
            for idx, item in enumerate(lista_unificada):
                if str(item.get("categoria_fase", "")).strip() == fase:
                    ultimo_indice_fase = idx

            if ultimo_indice_fase is not None:
                lista_unificada.insert(ultimo_indice_fase + 1, item_adaptado)
            else:
                lista_unificada.append(item_adaptado)

        except (KeyError, ValueError, TypeError):
            continue

    return lista_unificada


# --- GESTÃO DE ESTADO E PERSISTÊNCIA DE DOCUMENTOS APR ---
def criar_df_revisao_padrao(data_ref: datetime.date, autor: str) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Rev": 0,
                "Data": data_ref.strftime("%d/%m/%Y"),
                "Autor": autor.strip() or "Autor",
                "Descrição": "Emissão Inicial",
            }
        ]
    )


def sanitizar_historico_revisao(df: pd.DataFrame, data_fallback: datetime.date, autor_fallback: str) -> list[dict]:
    """Normaliza as linhas do data_editor para serialização segura em JSONB e ReportLab."""
    registros_limpos: list[dict] = []
    if df is None or df.empty:
        return criar_df_revisao_padrao(data_fallback, autor_fallback).to_dict("records")

    for idx, row in df.iterrows():
        rev_raw = row.get("Rev", idx)
        try:
            rev_val = int(float(rev_raw)) if pd.notna(rev_raw) and str(rev_raw).strip() != "" else idx
        except (ValueError, TypeError):
            rev_val = idx

        data_raw = row.get("Data")
        data_val = (
            str(data_raw).strip()
            if pd.notna(data_raw) and str(data_raw).strip()
            else data_fallback.strftime("%d/%m/%Y")
        )

        autor_raw = row.get("Autor")
        autor_val = (
            str(autor_raw).strip()
            if pd.notna(autor_raw) and str(autor_raw).strip()
            else (autor_fallback.strip() or "Autor")
        )

        desc_raw = row.get("Descrição")
        desc_val = str(desc_raw).strip() if pd.notna(desc_raw) and str(desc_raw).strip() else ""

        if desc_val or pd.notna(row.get("Rev")):
            registros_limpos.append(
                {
                    "Rev": rev_val,
                    "Data": data_val,
                    "Autor": autor_val,
                    "Descrição": desc_val or "Emissão Inicial",
                }
            )

    if not registros_limpos:
        return criar_df_revisao_padrao(data_fallback, autor_fallback).to_dict("records")

    return registros_limpos


def sincronizar_estado_apr(doc: dict | None) -> None:
    """Carrega os campos de uma APR salva ou limpa o formulário para uma nova APR."""
    for k in [key for key in st.session_state.keys() if str(key).startswith("obs_")]:
        del st.session_state[k]
    st.session_state.pop("apr_pdf_pronto", None)

    if doc is None:
        hoje = datetime.date.today()
        st.session_state["apr_colaborador"] = ""
        st.session_state["apr_data"] = hoje
        st.session_state["apr_os_num"] = ""
        st.session_state["apr_local"] = ""
        st.session_state["apr_sensores"] = []
        st.session_state["apr_rev_base_df"] = criar_df_revisao_padrao(hoje, "Autor")
    else:
        try:
            data_parsed = datetime.date.fromisoformat(str(doc.get("data_apr", ""))[:10])
        except ValueError:
            data_parsed = datetime.date.today()

        colab_saved = str(doc.get("colaborador") or "")
        sensores_saved = [s for s in (doc.get("sensores") or []) if s in SENSORES_DISPONIVEIS]
        hist_saved = doc.get("historico_revisao") or []

        st.session_state["apr_colaborador"] = colab_saved
        st.session_state["apr_data"] = data_parsed
        st.session_state["apr_os_num"] = str(doc.get("os_num") or "")
        st.session_state["apr_local"] = str(doc.get("local_operacao") or "")
        st.session_state["apr_sensores"] = sensores_saved
        st.session_state["apr_rev_base_df"] = (
            pd.DataFrame(hist_saved)
            if hist_saved
            else criar_df_revisao_padrao(data_parsed, colab_saved)
        )

        controles_saved = doc.get("controles_especificos") or {}
        if isinstance(controles_saved, dict):
            for risco_id, texto_obs in controles_saved.items():
                if texto_obs and str(texto_obs).strip() and str(texto_obs).strip() != "N/A":
                    st.session_state[f"obs_{risco_id}"] = str(texto_obs)

    st.session_state["apr_editor_version"] = st.session_state.get("apr_editor_version", 0) + 1


def coletar_controles_sessao() -> dict[str, str]:
    """Coleta todos os controles adicionais preenchidos na sessão atual."""
    controles: dict[str, str] = {}
    for key, val in st.session_state.items():
        if str(key).startswith("obs_") and val and str(val).strip():
            risco_id = str(key)[4:]
            controles[risco_id] = str(val).strip()
    return controles


def salvar_ou_atualizar_apr(
    doc_id: int | None,
    os_num: str,
    local: str,
    colaborador: str,
    data_apr: datetime.date,
    selecao_sensores: list[str],
    historico_records: list[dict],
    usuario_atual: str,
) -> tuple[bool, int | None, str]:
    """Insere uma nova APR ou atualiza o registro existente no Supabase."""
    supabase = get_supabase_client()
    if supabase is None:
        return False, doc_id, "Conexão com o Supabase indisponível."

    revisao_atual = max(
        [int(item.get("Rev", 0)) for item in historico_records if isinstance(item.get("Rev"), int)],
        default=0,
    )

    payload = {
        "os_num": os_num.strip(),
        "local_operacao": local.strip(),
        "colaborador": colaborador.strip(),
        "data_apr": data_apr.isoformat(),
        "revisao_atual": revisao_atual,
        "sensores": list(selecao_sensores),
        "historico_revisao": historico_records,
        "controles_especificos": coletar_controles_sessao(),
        "atualizado_por": usuario_atual,
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }

    try:
        if doc_id is not None:
            supabase.table("apr_documentos").update(payload).eq("id", doc_id).execute()
            load_apr_documentos.clear()
            return True, doc_id, f"APR da OS {os_num.strip()} (Rev {revisao_atual}) atualizada com sucesso."
        else:
            response = supabase.table("apr_documentos").insert(payload).execute()
            novo_id = int(response.data[0]["id"]) if response.data else None
            load_apr_documentos.clear()
            return True, novo_id, f"APR da OS {os_num.strip()} (Rev {revisao_atual}) gravada com sucesso."
    except Exception as exc:
        if "42501" in str(exc):
            return False, doc_id, "Permissão negada (RLS) ao salvar APR no Supabase."
        return False, doc_id, "Não foi possível salvar a APR no Supabase no momento."


# --- INICIALIZAÇÃO DA BASE DE RISCOS ---
try:
    riscos_db = load_data()
except FileNotFoundError:
    st.error("Arquivo base 'riscos_db_clean.json' não encontrado no diretório da aplicação.")
    st.stop()
except json.JSONDecodeError:
    st.error("Erro de estrutura no arquivo 'riscos_db_clean.json'.")
    st.stop()

mapa_niveis_4sas, formato_nivel_int = construir_mapa_niveis(riscos_db)
riscos_totais = integrar_riscos_ordenados(
    riscos_db, load_custom_riscos(), mapa_niveis_4sas, formato_nivel_int
)

# --- MENU SUSPENSO DE APRS GERADAS (BARRA LATERAL) ---
docs_salvos = load_apr_documentos()
docs_por_id = {int(d["id"]): d for d in docs_salvos if d.get("id") is not None}
opcoes_menu_apr = [None] + list(docs_por_id.keys())

# Aplica seleção pendente ANTES de instanciar o widget selectbox
if "apr_pending_select_id" in st.session_state:
    st.session_state["apr_selector_menu"] = st.session_state.pop("apr_pending_select_id")

if "apr_selector_menu" not in st.session_state or st.session_state["apr_selector_menu"] not in opcoes_menu_apr:
    st.session_state["apr_selector_menu"] = None

st.sidebar.header("📂 Gerenciar APRs")
apr_selecionada_id = st.sidebar.selectbox(
    "Selecione para editar ou crie nova:",
    options=opcoes_menu_apr,
    key="apr_selector_menu",
    format_func=lambda doc_id: (
        "➕ Criar Nova APR"
        if doc_id is None
        else f"OS {docs_por_id[doc_id].get('os_num', '')} - {docs_por_id[doc_id].get('local_operacao', '')} (Rev {docs_por_id[doc_id].get('revisao_atual', 0)})"
    ),
)

# Sincroniza campos sempre que o usuário alternar entre Nova APR e uma APR existente
if st.session_state.get("apr_doc_carregado_id", "__INIT__") != apr_selecionada_id:
    doc_alvo = docs_por_id.get(apr_selecionada_id) if apr_selecionada_id is not None else None
    sincronizar_estado_apr(doc_alvo)
    st.session_state["apr_doc_carregado_id"] = apr_selecionada_id

# Garante chaves iniciais dos widgets da barra lateral
st.session_state.setdefault("apr_colaborador", "")
st.session_state.setdefault("apr_data", datetime.date.today())
st.session_state.setdefault("apr_os_num", "")
st.session_state.setdefault("apr_local", "")
st.session_state.setdefault("apr_sensores", [])
st.session_state.setdefault(
    "apr_rev_base_df",
    criar_df_revisao_padrao(st.session_state["apr_data"], "Autor"),
)
st.session_state.setdefault("apr_editor_version", 0)

# --- BARRA LATERAL: CAMPANHA, EQUIPAMENTOS E REVISÃO ---
st.sidebar.header("1. Detalhes da Campanha")
colaborador = st.sidebar.text_input("Nome do Colaborador", key="apr_colaborador")
data_apr = st.sidebar.date_input("Data da APR", key="apr_data")
os_num = st.sidebar.text_input("Número da OS", key="apr_os_num")
local = st.sidebar.text_input("Local da Operação", key="apr_local")

st.sidebar.header("2. Seleção de Equipamentos")
selecao_sensores = st.sidebar.multiselect(
    "Marque os sensores da OS:",
    SENSORES_DISPONIVEIS,
    key="apr_sensores",
)

st.sidebar.header("3. Controle de Revisão")
editor_key = f"apr_revision_history_{st.session_state['apr_editor_version']}"
historico_df = st.sidebar.data_editor(
    st.session_state["apr_rev_base_df"],
    num_rows="dynamic",
    use_container_width=True,
    key=editor_key,
)

if st.sidebar.button("➕ Adicionar Nova Revisão", use_container_width=True):
    registros_atuais = sanitizar_historico_revisao(historico_df, data_apr, colaborador)
    proxima_rev = max([r["Rev"] for r in registros_atuais], default=0) + 1
    registros_atuais.append(
        {
            "Rev": proxima_rev,
            "Data": datetime.date.today().strftime("%d/%m/%Y"),
            "Autor": colaborador.strip() or "Autor",
            "Descrição": "Atualização de riscos",
        }
    )
    st.session_state["apr_rev_base_df"] = pd.DataFrame(registros_atuais)
    st.session_state["apr_editor_version"] += 1
    st.rerun()

# Opção de excluir APR quando uma existente estiver selecionada
if apr_selecionada_id is not None:
    with st.sidebar.expander("🗑️ Excluir APR Selecionada", expanded=False):
        st.caption("Remove permanentemente este registro do menu de APRs salvas.")
        confirmar_exclusao = st.checkbox(
            "Confirmar exclusão desta APR",
            key=f"confirm_del_apr_{apr_selecionada_id}",
        )
        if st.button(
            "Excluir APR do Sistema",
            disabled=not confirmar_exclusao,
            use_container_width=True,
        ):
            supabase_del = get_supabase_client()
            if supabase_del is None:
                st.error("Conexão com o Supabase indisponível.")
            else:
                try:
                    supabase_del.table("apr_documentos").delete().eq("id", apr_selecionada_id).execute()
                    load_apr_documentos.clear()
                    st.session_state["apr_pending_select_id"] = None
                    st.session_state["apr_doc_carregado_id"] = "__DELETED__"
                    st.session_state.pop("apr_pdf_pronto", None)
                    st.rerun()
                except Exception:
                    st.error("Não foi possível excluir a APR. Verifique as permissões no Supabase.")

# Lógica de filtragem (mantém a ordem agrupada por disciplina)
riscos_filtrados = []
for r in riscos_totais:
    tags = r.get("sensores_aplicaveis", ["Geral"])
    if "Geral" in tags:
        riscos_filtrados.append(r)
    elif any(sensor in tags for sensor in selecao_sensores):
        riscos_filtrados.append(r)

# --- ÁREA PRINCIPAL ---
st.title("Avaliação Preliminar de Risco (APR)")

if os_num and local and colaborador and selecao_sensores:
    historico_limpo = sanitizar_historico_revisao(historico_df, data_apr, colaborador)
    rev_vigente = max([item["Rev"] for item in historico_limpo], default=0)
    modo_badge = (
        f"Editando APR Salva (Rev {rev_vigente})"
        if apr_selecionada_id is not None
        else f"Nova APR (Rev {rev_vigente})"
    )

    st.success(
        f"**Status:** {modo_badge} | **Colaborador:** {colaborador} | **Data:** {data_apr.strftime('%d/%m/%Y')} | **OS:** {os_num} | **Local:** {local}"
    )

    fases = sorted(list(set([r["categoria_fase"] for r in riscos_filtrados])))
    aba_selecionada = st.selectbox(
        "Selecione a Fase para Revisão de Riscos:",
        fases,
        key="apr_fase_selecionada",
    )

    riscos_fase = [r for r in riscos_filtrados if r["categoria_fase"] == aba_selecionada]
    proximo_codigo_preview = gerar_proximo_id_fase(riscos_totais, aba_selecionada)
    st.markdown(f"### Riscos Mapeados: {aba_selecionada} ({len(riscos_fase)} aplicáveis)")

    # --- FORMULÁRIO ISOLADO PARA NOVO RISCO / PERIGO ---
    with st.expander("➕ Acrescentar Novo Risco / Perigo nesta Fase", expanded=False):
        st.info(
            f"📌 **Fase vinculada automaticamente:** {aba_selecionada} | **Código atribuído:** `{proximo_codigo_preview}`"
        )
        with st.form("form_novo_risco", clear_on_submit=True):
            escopo_sensores = st.radio(
                "Aplicabilidade deste risco:",
                options=[
                    "Apenas aos sensores marcados nesta OS",
                    "Geral (todas as campanhas)",
                ],
                horizontal=True,
            )

            col_id1, col_id2 = st.columns(2)
            with col_id1:
                nova_tarefa = st.text_input("Tarefa / Atividade *", max_chars=150)
            with col_id2:
                novo_perigo = st.text_input("Perigo Identificado *", max_chars=150)

            novas_consequencias = st.text_area(
                "Possíveis Consequências *", height=80, max_chars=500
            )
            novas_medidas = st.text_area(
                "Mitigação Padrão 4SAS *", height=80, max_chars=600
            )

            col_r1, col_r2 = st.columns(2)
            with col_r1:
                st.markdown("**🔴 Risco Inicial**")
                sev_inicial = st.selectbox("Severidade Inicial *", options=[1, 2, 3, 4, 5], index=2)
                prob_inicial = st.selectbox("Probabilidade Inicial *", options=[1, 2, 3, 4, 5], index=2)

            with col_r2:
                st.markdown("**🟢 Risco Residual (após mitigação)**")
                sev_residual = st.selectbox("Severidade Residual *", options=[1, 2, 3, 4, 5], index=1)
                prob_residual = st.selectbox("Probabilidade Residual *", options=[1, 2, 3, 4, 5], index=0)

            submitted = st.form_submit_button(
                "💾 Gravar Risco na Base e Incluir na APR",
                type="primary",
                use_container_width=True,
            )

            if submitted:
                tarefa_clean = nova_tarefa.strip()
                perigo_clean = novo_perigo.strip()
                conseq_clean = novas_consequencias.strip()
                medidas_clean = novas_medidas.strip()

                if not (tarefa_clean and perigo_clean and conseq_clean and medidas_clean):
                    st.error("Preencha todos os campos obrigatórios (*) antes de gravar.")
                else:
                    supabase_client = get_supabase_client()
                    if supabase_client is None:
                        st.error("Conexão com o Supabase indisponível. Verifique as credenciais em Secrets.")
                    else:
                        sensores_gravar = (
                            ["Geral"]
                            if escopo_sensores == "Geral (todas as campanhas)"
                            else list(selecao_sensores)
                        )
                        nivel_ini_calc = calcular_nivel_risco(
                            sev_inicial, prob_inicial, mapa_niveis_4sas, formato_nivel_int
                        )
                        nivel_res_calc = calcular_nivel_risco(
                            sev_residual, prob_residual, mapa_niveis_4sas, formato_nivel_int
                        )

                        payload = {
                            "categoria_fase": aba_selecionada,
                            "tarefa": tarefa_clean,
                            "perigo": perigo_clean,
                            "consequencias": conseq_clean,
                            "sensores_aplicaveis": sensores_gravar,
                            "sev_inicial": int(sev_inicial),
                            "prob_inicial": int(prob_inicial),
                            "nivel_inicial": str(nivel_ini_calc),
                            "medidas_padrao": medidas_clean,
                            "sev_residual": int(sev_residual),
                            "prob_residual": int(prob_residual),
                            "nivel_residual": str(nivel_res_calc),
                            "criado_por": obter_identificacao_usuario(current_user, colaborador),
                        }

                        try:
                            supabase_client.table("apr_riscos_customizados").insert(payload).execute()
                            load_custom_riscos.clear()
                            st.rerun()
                        except Exception as exc:
                            if "42501" in str(exc):
                                st.error("Permissão negada (RLS) ao gravar no Supabase. Verifique as políticas da tabela.")
                            else:
                                st.error("Não foi possível gravar o risco no Supabase. Verifique sua conexão e tente novamente.")

    # --- LISTAGEM DOS RISCOS DA FASE ---
    for risco in riscos_fase:
        with st.expander(f"{risco['id']} - {risco['tarefa']} | {risco['perigo']}"):
            st.write(f"**Possíveis Consequências:** {risco['consequencias']}")

            col1, col2 = st.columns(2)
            with col1:
                st.warning(
                    f"🔴 **Risco Inicial:** Severidade {risco['risco_inicial']['severidade']} x Probabilidade {risco['risco_inicial']['probabilidade']} = Nível {risco['risco_inicial']['nivel']}"
                )
                st.write("**Mitigação Padrão 4SAS:**")
                st.info(risco["mitigacao"]["medidas_padrao"])

            with col2:
                st.success(
                    f"🟢 **Risco Residual:** Severidade {risco['risco_residual']['severidade']} x Probabilidade {risco['risco_residual']['probabilidade']} = Nível {risco['risco_residual']['nivel']}"
                )
                st.text_area(
                    "Adicionar controlo específico para esta campanha (Opcional):",
                    key=f"obs_{risco['id']}",
                )

    st.divider()
    st.subheader("Finalizar Documentação")

    if "apr_flash_success" in st.session_state:
        st.success(st.session_state.pop("apr_flash_success"))
    if "apr_flash_toast" in st.session_state:
        st.toast(st.session_state.pop("apr_flash_toast"))

    col_acao1, col_acao2 = st.columns(2)
    with col_acao1:
        salvar_clicado = st.button(
            "💾 Salvar / Atualizar APR",
            use_container_width=True,
        )
    with col_acao2:
        gerar_pdf_clicado = st.button(
            "📄 Gerar Relatório PDF da APR",
            type="primary",
            use_container_width=True,
        )

    usuario_logado_str = obter_identificacao_usuario(current_user, colaborador)

    if salvar_clicado:
        ok, doc_salvo_id, msg = salvar_ou_atualizar_apr(
            apr_selecionada_id,
            os_num,
            local,
            colaborador,
            data_apr,
            selecao_sensores,
            historico_limpo,
            usuario_logado_str,
        )
        if ok:
            st.session_state.pop("apr_pdf_pronto", None)
            if doc_salvo_id is not None and apr_selecionada_id is None:
                st.session_state["apr_pending_select_id"] = doc_salvo_id
                st.session_state["apr_doc_carregado_id"] = doc_salvo_id
                st.session_state["apr_flash_success"] = msg
                st.rerun()
            else:
                st.success(msg)
        else:
            st.error(msg)

    if gerar_pdf_clicado:
        with st.spinner("A gravar APR e desenhar matriz de risco em PDF..."):
            ok, doc_salvo_id, msg = salvar_ou_atualizar_apr(
                apr_selecionada_id,
                os_num,
                local,
                colaborador,
                data_apr,
                selecao_sensores,
                historico_limpo,
                usuario_logado_str,
            )

            try:
                riscos_para_pdf = copy.deepcopy(riscos_filtrados)
                for risco in riscos_para_pdf:
                    mitigacao = risco.setdefault("mitigacao", {})
                    chave_controle = f"obs_{risco.get('id')}"
                    controle_adicional = st.session_state.get(chave_controle)
                    if not controle_adicional or not str(controle_adicional).strip():
                        controle_adicional = mitigacao.get("controle_adicional", "N/A")
                    mitigacao["controle_adicional"] = str(controle_adicional).strip()

                pdf_bytes = criar_pdf_apr(
                    os_num,
                    local,
                    selecao_sensores,
                    riscos_para_pdf,
                    colaborador,
                    data_apr.strftime("%d/%m/%Y"),
                    historico_limpo,
                )
                nome_arquivo_pdf = f"APR_4SAS_OS_{os_num.strip()}_Rev{rev_vigente}.pdf".replace(" ", "_")
                st.session_state["apr_pdf_pronto"] = {
                    "bytes": pdf_bytes,
                    "filename": nome_arquivo_pdf,
                }

                if ok:
                    if doc_salvo_id is not None and apr_selecionada_id is None:
                        st.session_state["apr_pending_select_id"] = doc_salvo_id
                        st.session_state["apr_doc_carregado_id"] = doc_salvo_id
                        st.session_state["apr_flash_toast"] = msg
                        st.rerun()
                    else:
                        st.toast(msg)
                else:
                    st.warning(f"PDF gerado apenas localmente: {msg}")
            except Exception:
                st.error("Falha ao gerar o arquivo PDF da APR. Verifique os dados preenchidos e tente novamente.")

    if "apr_pdf_pronto" in st.session_state:
        st.download_button(
            label="📥 Baixar PDF Finalizado",
            data=st.session_state["apr_pdf_pronto"]["bytes"],
            file_name=st.session_state["apr_pdf_pronto"]["filename"],
            mime="application/pdf",
            type="primary",
            use_container_width=True,
        )
else:
    st.info(
        "👈 Selecione uma APR salva no topo da barra lateral ou preencha Colaborador, Data, OS, Local e Sensores para criar uma nova."
    )