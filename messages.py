"""Formato das mensagens trocadas entre os agentes.

Define o vocabulário comum (ontologia, performativas e tipos de mensagem), o
envelope ACL e a criação, codificação e validação das mensagens FIPA-ACL em JSON.
"""
import json
from uuid import uuid4          # Para gerar os id's das mensagens praticamente únicos
from copy import deepcopy       # Para criar cópias dos dicionários
from typing import Any, Mapping
from config import TRANSPORT_TYPES
from datetime import datetime, timezone

# Todas as mensagens trocadas entre os agentes seguem uma estrutura comum:
    # Message Id, Ontology, Performative, Protocol, Type, Payload, Sender, Receiver, Timestamp

#Message Id é um identificador único para cada mensagem, que permite aos agentes distinguir mensagens diferentes. (String)

# Forma de definir um vocabulário comum que os agentes utilizam para compreender a informação que trocam
# Necessário para distinguir mensagens pertencentes ao nosso sistema de mensagens pertencentes a outro contexto
ontology = "natural-disaster-response"     #todas as mensagens pertencem ao domínio da resposta a catástrofes naturais

# Conjunto de valores permitidos para o campo "performative" das mensagens
PERFORMATIVES = {
    "cfp",
    "request",
    "agree",
    "refuse",
    "propose",
    "accept_proposal",
    "reject_proposal",
    "inform",
    "failure",
    "cancel",
}

# Tipo de mensagens que podem ser enviadas e recebidas pelos agentes
MESSAGE_TYPES = {
    "resource_request",
    "warehouse_response",
    "stock_reservation",
    "reservation_response",
    "cancellation_response",
    "transport_request",
    "transport_response",
    "delivery_authorization",
    "delivery_authorization_response",
    "delivery_completed",
    "delivery_failed",
    "delivery_status_request",
    "delivery_status_response",
    "cargo_returned",
    "cargo_return_response",
    "stock_reservation_keepalive",
    "stock_reservation_keepalive_response",
    "pickup_rejected",
    "scout_vote_request",
    "scout_vote",
    "status_update",
    "road_report",
    "cancellation",
    "pickup_completed",
    "rescue_assignment",
    "rescue_assignment_response",
    "rescue_award",
    "rescue_completed",
    "rescue_cancellation",
    "ambulance_status_update",
    # Páginas amarelas (Directory Facilitator)
    "df_register",
    "df_register_response",
    "df_search",
    "df_search_response",
}

# Performativas FIPA permitidas para cada tipo de mensagem.
# O significado da mensagem (propor, recusar, aceitar...) é dado pela
# performativa; o campo "status" do payload mantém-se por compatibilidade
# e tem de ser coerente com ela (ver check_performative_consistency).
ALLOWED_PERFORMATIVES = {
    # Contract Net: DP -> armazéns
    "resource_request": {"cfp"},
    "warehouse_response": {"propose", "refuse"},
    "stock_reservation": {"accept_proposal"},
    "reservation_response": {"inform", "failure"},
    "cancellation": {"cancel", "reject_proposal"},
    "cancellation_response": {"inform"},
    # Contract Net: DP -> transportes
    "transport_request": {"cfp"},
    "transport_response": {"propose", "refuse"},
    "delivery_authorization": {"accept_proposal"},
    "delivery_authorization_response": {"inform", "refuse"},
    "pickup_completed": {"inform"},
    "delivery_completed": {"inform"},
    "delivery_failed": {"failure"},
    "delivery_status_request": {"request"},
    "delivery_status_response": {"inform"},
    "cargo_returned": {"inform"},
    "cargo_return_response": {"inform"},
    "stock_reservation_keepalive": {"inform"},
    "stock_reservation_keepalive_response": {"inform"},
    "pickup_rejected": {"failure"},
    "scout_vote_request": {"request"},
    "scout_vote": {"inform"},
    # Contract Net: DP -> ambulâncias
    "rescue_assignment": {"cfp"},
    "rescue_assignment_response": {"propose", "refuse"},
    "rescue_award": {"accept_proposal", "reject_proposal"},
    "rescue_completed": {"inform", "failure"},
    "rescue_cancellation": {"cancel"},
    # Informação sem protocolo de negociação
    "status_update": {"inform"},
    "road_report": {"inform"},
    "ambulance_status_update": {"inform"},
    # FIPA-Request com o DF (páginas amarelas)
    "df_register": {"request"},
    "df_register_response": {"inform"},
    "df_search": {"request"},
    "df_search_response": {"inform"},
}

# Protocolo FIPA a que cada tipo de mensagem pertence (None = mensagem
# informativa isolada, fora de uma negociação).
PROTOCOL_BY_TYPE = {
    "resource_request": "fipa-contract-net",
    "warehouse_response": "fipa-contract-net",
    "stock_reservation": "fipa-contract-net",
    "reservation_response": "fipa-contract-net",
    "cancellation": "fipa-contract-net",
    "cancellation_response": "fipa-contract-net",
    "transport_request": "fipa-contract-net",
    "transport_response": "fipa-contract-net",
    "delivery_authorization": "fipa-contract-net",
    "delivery_authorization_response": "fipa-contract-net",
    "pickup_completed": "fipa-contract-net",
    "delivery_completed": "fipa-contract-net",
    "delivery_failed": "fipa-contract-net",
    "delivery_status_request": "fipa-request",
    "delivery_status_response": "fipa-request",
    "cargo_returned": "fipa-request",
    "cargo_return_response": "fipa-request",
    "stock_reservation_keepalive": None,
    "stock_reservation_keepalive_response": None,
    "pickup_rejected": None,
    "scout_vote_request": "borda-voting",
    "scout_vote": "borda-voting",
    "rescue_assignment": "fipa-contract-net",
    "rescue_assignment_response": "fipa-contract-net",
    "rescue_award": "fipa-contract-net",
    "rescue_completed": "fipa-contract-net",
    "rescue_cancellation": "fipa-contract-net",
    "status_update": None,
    "road_report": None,
    "ambulance_status_update": None,
    "df_register": "fipa-request",
    "df_register_response": "fipa-request",
    "df_search": "fipa-request",
    "df_search_response": "fipa-request",
}

# ---------------------------------------------------------------- envelope ACL
# Uma mensagem FIPA-ACL tem um envelope (performativa, protocolo, ontologia,
# id da conversa...) e um conteúdo. O conteúdo vai no corpo da mensagem SPADE
# (JSON); o envelope vai nos metadados da mensagem SPADE, onde o recetor o
# pode ler sem abrir o conteúdo.
ACL_LANGUAGE = "json"

# Campos do payload que identificam a conversa a que a mensagem pertence
CONVERSATION_KEYS = ("req_id", "rescue_id", "vote_id", "search_id", "delivery_id", "road_id", "agent_id")


def fipa_performative(performative: str) -> str:
    """Nome FIPA da performativa (accept_proposal -> accept-proposal).

    Args:
        performative (str): Performativa em snake_case.

    Returns:
        str: Nome FIPA, com hífenes.
    """
    return performative.replace("_", "-")


def conversation_id(payload: Mapping[str, Any]):
    """Identificador da conversa (o pedido, o resgate, a votação...).

    Args:
        payload (Mapping[str, Any]): Conteúdo da mensagem.

    Returns:
        str | None: Identificador da conversa, ou None se o conteúdo não tiver nenhum.
    """
    if not isinstance(payload, Mapping):
        return None
    for key in CONVERSATION_KEYS:
        value = payload.get(key)
        if value:
            return str(value)
    return None


def acl_envelope(message: Mapping[str, Any]) -> dict:
    """Metadados ACL da mensagem SPADE (todos texto).

    Args:
        message (Mapping[str, Any]): Mensagem do projeto.

    Returns:
        dict: Metadados ACL (performative, ontology, language, protocol, ...).
    """
    envelope = {
        "performative": fipa_performative(message["performative"]),
        "ontology": message["ontology"],
        "language": ACL_LANGUAGE,
        "reply-with": message["message_id"],
    }
    if message.get("protocol"):
        envelope["protocol"] = message["protocol"]
    conversation = conversation_id(message["payload"])
    if conversation:
        envelope["conversation-id"] = conversation
    return envelope


def check_envelope(metadata: Mapping[str, Any], message: Mapping[str, Any]) -> None:
    """Confirma que o envelope recebido diz o mesmo que o conteúdo.

    Args:
        metadata (Mapping[str, Any]): Metadados recebidos com a mensagem SPADE.
        message (Mapping[str, Any]): Mensagem descodificada.

    Raises:
        MessageValidationError: Se algum metadado não corresponder ao conteúdo.
    """
    expected = acl_envelope(message)
    for key in ("performative", "ontology", "protocol", "conversation-id"):
        if metadata.get(key) != expected.get(key):
            raise MessageValidationError(
                f"Envelope ACL incoerente em '{key}': "
                f"{metadata.get(key)!r} != {expected.get(key)!r}"
            )

# Para os tipos com "status" no payload: que performativa corresponde
# a uma resposta negativa. As restantes respostas usam a outra performativa
# permitida para o tipo.
NEGATIVE_PERFORMATIVE = {
    "warehouse_response": ("refuse", {"rejected"}),
    "transport_response": ("refuse", {"rejected"}),
    "reservation_response": ("failure", {"rejected"}),
    "delivery_authorization_response": ("refuse", {"rejected"}),
    "rescue_assignment_response": ("refuse", {"rejected"}),
}


def performative_for(message_type: str, status: str) -> str:
    """Devolve a performativa FIPA certa para uma resposta com este status.

    Args:
        message_type (str): Tipo da mensagem.
        status (str): Estado indicado na resposta.

    Returns:
        str: Performativa a usar.
    """
    negative, negative_statuses = NEGATIVE_PERFORMATIVE[message_type]
    if status in negative_statuses:
        return negative
    (positive,) = ALLOWED_PERFORMATIVES[message_type] - {negative}
    return positive


def check_performative_consistency(message: Mapping[str, Any]) -> None:
    """Garante que a performativa e o status do payload dizem o mesmo.

    Args:
        message (Mapping[str, Any]): Mensagem do projeto.

    Raises:
        MessageValidationError: Se a performativa não corresponder ao estado do payload.
    """
    if message["type"] == "rescue_completed":
        failed = message["payload"].get("result") == "mission_failed"
        if failed != (message["performative"] == "failure"):
            raise MessageValidationError(
                "rescue_completed: 'failure' se e só se result = mission_failed."
            )
        return

    if message["type"] == "rescue_award":
        accepted = message["payload"].get("accepted") is True
        if accepted != (message["performative"] == "accept_proposal"):
            raise MessageValidationError(
                "rescue_award: 'accept_proposal' se e só se accepted = True."
            )
        return

    rule = NEGATIVE_PERFORMATIVE.get(message["type"])
    if rule is None:
        return
    negative, negative_statuses = rule
    is_negative_status = message["payload"].get("status") in negative_statuses
    if is_negative_status != (message["performative"] == negative):
        raise MessageValidationError(
            f"Performativa '{message['performative']}' incoerente com o status "
            f"'{message['payload'].get('status')}' em {message['type']}."
        )

#Payload são a informação específica que o agente quer transmitir ao outro agente, dependendo do tipo de mensagem que está a ser enviada. (Dicionário)

#Sender e Receiver são os identificadores dos agentes que estão a enviar e a receber a mensagem. (Strings)

#Timestamp indica quando é que a mensagem foi criada/enviada. (String no formato ISO 8601)

# Exceção personalizada para erros de validação de mensagens (tipo mandar pedidos negativos,...)
# Utilizado mais tarde para levantar exceções quando uma mensagem não estiver de acordo com as regras definidas
class MessageValidationError(Exception):
    """Erro levantado quando uma mensagem não cumpre o formato definido."""
    pass

# Função para verificar se uma mensagem está corretamente construída antes de ser enviada ou depois de ser recebida.
def validate_message(message: Mapping[str, Any]) -> None:
    """Valida a estrutura completa de uma mensagem (campos, tipos e conteúdo).

    Args:
        message (Mapping[str, Any]): Mensagem a validar.

    Raises:
        MessageValidationError: Se a mensagem for inválida.
    """
    if not isinstance(message, Mapping):        # Verifica se a mensagem é um objeto do tipo Mapping (como um dicionário)
        raise MessageValidationError(
            "A mensagem tem de ser um objeto com campos."
        )

    #_____MESSAGE_ID_____

    if "message_id" not in message:             # Verifica se a mensagem contem o campo message_id
        raise MessageValidationError(
            "A mensagem não contém o campo 'message_id'."
        )

    if not isinstance(message["message_id"], str) or not message["message_id"].strip():         # Verifica se o valor do campo message_id é texto e não é uma string vazia
        raise MessageValidationError(
            "O campo 'message_id' tem de conter um identificador válido."
        )

    #_____ONTOLOGY_____

    if "ontology" not in message:               # Verifica se a mensagem contem o campo ontology
        raise MessageValidationError(
            "A mensagem não contém o campo 'ontology'."
        )

    if message["ontology"] != ontology:        # Verifica se o valor do campo ontology é igual ao vocabulário definido no início do ficheiro (natural-disaster-response)
        raise MessageValidationError(
            "A mensagem pertence a uma ontology diferente."
        )

    #_____PERFORMATIVE_____

    if "performative" not in message:           # Verifica se a mensagem contem o campo performative
        raise MessageValidationError(
            "A mensagem não contém o campo 'performative'."
        )

    if message["performative"] not in PERFORMATIVES:        # Verifica se o valor do campo performative está dentro do conjunto de valores permitidos (Lista de cima)
        raise MessageValidationError(
            "A mensagem contém um performative não permitido."
        )

    #_____TYPE_____

    if "type" not in message:                   # Verifica se a mensagem contem o campo type
        raise MessageValidationError(
            "A mensagem não contém o campo 'type'."
        )

    if message["type"] not in MESSAGE_TYPES:    # Verifica se o valor do campo type está dentro do conjunto de valores permitidos (Lista de cima)
        raise MessageValidationError(
            "A mensagem contém um type não permitido."
        )

    # Verifica se a performativa é permitida para este tipo de mensagem (FIPA)
    allowed = ALLOWED_PERFORMATIVES.get(message["type"])
    if allowed is not None and message["performative"] not in allowed:
        raise MessageValidationError(
            f"A performativa '{message['performative']}' não é permitida em "
            f"'{message['type']}' (permitidas: {sorted(allowed)})."
        )

    #_____PROTOCOL_____

    if "protocol" in message and message["protocol"] != PROTOCOL_BY_TYPE.get(message["type"]):
        raise MessageValidationError(
            "O campo 'protocol' não corresponde ao protocolo do tipo de mensagem."
        )

    #_____PAYLOAD_____

    if "payload" not in message:                # Verifica se a mensagem contem o campo payload
        raise MessageValidationError(
            "A mensagem não contém o campo 'payload'."
        )

    if not isinstance(message["payload"], dict):        # Verifica se o valor do campo payload é um dicionário
        raise MessageValidationError(
            "O campo 'payload' tem de ser um dicionário."
        )

    #_____SENDER_____

    if "sender" not in message:                 # Verifica se a mensagem contem o campo sender (o agente que envia a mensagem)
        raise MessageValidationError(
            "A mensagem não contém o campo 'sender'."
        )

    if not isinstance(message["sender"], str) or not message["sender"].strip():         # Verifica se o valor do campo sender é texto e não é uma string vazia
        raise MessageValidationError(
            "O campo 'sender' tem de conter um identificador válido."
        )

    #_____RECEIVER_____

    if "receiver" not in message:               # Verifica se a mensagem contem o campo receiver
        raise MessageValidationError(
            "A mensagem não contém o campo 'receiver'."
        )

    if not isinstance(message["receiver"], str) or not message["receiver"].strip():     # Verifica se o valor do campo receiver é texto e não é uma string vazia
        raise MessageValidationError(
            "O campo 'receiver' tem de conter um identificador válido."
        )

    #_____TIMESTAMP_____

    if "timestamp" not in message:              # Verifica se a mensagem contem o campo timestamp
        raise MessageValidationError(
              "A mensagem não contém o campo 'timestamp'."
        )

    # Usamos o datetime para verificar se a data e a hora estão num formato válido.
    try:
        timestamp = datetime.fromisoformat(message["timestamp"])        # Tenta interpretar o valor do campo timestamp como uma data e hora no formato ISO 8601
        
        if timestamp.tzinfo is None:            # Verifica se a data e hora não contém informação de fuso horário (tzinfo). Se não tiver, levanta um MessageValidationError
            raise MessageValidationError
    
    except (MessageValidationError, TypeError, ValueError):
        raise MessageValidationError(
            "O campo 'timestamp' tem de ter um formato de data e hora válido."
        )

    validate_payload(message["type"], message["payload"])

    check_performative_consistency(message)

# Função para construir uma mensagem com a estrutura correta
def create_message(performative: str, message_type: str, payload: dict, sender: str, receiver: str) -> dict:
    """Cria uma mensagem com identificador único e carimbo de tempo.

    Args:
        performative (str): Performativa FIPA-ACL.
        message_type (str): Tipo da mensagem.
        payload (dict): Conteúdo da mensagem.
        sender (str): Endereço de quem envia.
        receiver (str): Endereço de quem recebe.

    Returns:
        dict: Mensagem pronta a codificar.
    """
    message = {
        "message_id": str(uuid4()),            # Gera um identificador único para a mensagem
        "ontology": ontology,                  # Define a ontology da mensagem
        "performative": performative,          # Define o performative da mensagem
        "protocol": PROTOCOL_BY_TYPE.get(message_type),  # Protocolo FIPA da conversa (ou None)
        "type": message_type,                  # Define o type da mensagem
        "payload": deepcopy(payload),                    # Define o payload da mensagem
        "sender": sender,                      # Define o sender da mensagem
        "receiver": receiver,                  # Define o receiver da mensagem
        "timestamp": datetime.now(timezone.utc).isoformat()  # Define o timestamp da mensagem no formato ISO 8601 com fuso horário UTC
    }

    validate_message(message)                 # Valida a mensagem antes de retorná-la

    return message

# Função para transformar o dicionário numa string JSON
def encode_message(message: dict) -> str:
    """Valida a mensagem e converte-a para JSON.

    Args:
        message (dict): Mensagem a codificar.

    Returns:
        str: Mensagem em JSON.
    """
    validate_message(message)                  # Verificar se está corretamente construída

    return json.dumps(message, ensure_ascii=False)

# Função para transformar a string JSON num dicionário
def decode_message(data: str) -> dict:
    """Converte o JSON recebido numa mensagem e valida-a.

    Args:
        data (str): Mensagem em JSON.

    Returns:
        dict: Mensagem validada.

    Raises:
        MessageValidationError: Se o texto não for JSON ou a mensagem for inválida.
    """
    try:
        message = json.loads(data)          # Tenta interpretar a string JSON como um dicionário

    except json.JSONDecodeError:
        raise MessageValidationError(
            "A mensagem recebida não contém um JSON válido."
        )

    validate_message(message)                # Verifica se a mensagem está corretamente construída

    return message

# Já analisámos se a mensagem está corretamente construída, mas temos de ver se as mensagens têm informação coerente como que os agentes precisam.

# Os campos obrigatórios do payload de cada tipo de mensagem estão nas
# funções validate_* abaixo (uma por tipo; ver validate_payload).

# Função para validar os dados específicos de um pedido de recursos
def validate_resource_request(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de um pedido de recursos.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    if not payload:
        raise MessageValidationError("O payload não pode estar vazio.")

    required_fields = ["req_id", "resource", "quantity", "priority", "destination", "attempt"]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string não vazia.")

    if not isinstance(payload["resource"], str) or not payload["resource"].strip():
        raise MessageValidationError("resource tem de ser uma string não vazia.")

    if type(payload["quantity"]) is not int or payload["quantity"] <= 0:
        raise MessageValidationError("quantity tem de ser um inteiro positivo.")

    if type(payload["priority"]) is not int or payload["priority"] <= 0:
        raise MessageValidationError("priority tem de ser um inteiro positivo.")

    if not isinstance(payload["destination"], str) or not payload["destination"].strip():
        raise MessageValidationError("destination tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

# Função para validar os dados específicos de uma resposta do armazém
def validate_warehouse_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta do armazém.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    if not payload:
        raise MessageValidationError("O payload não pode estar vazio.")

    required_fields = ["req_id", "attempt", "status", "accepted_quantity", "reason"]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if payload["status"] not in {"accepted", "partially_accepted", "rejected"}:
        raise MessageValidationError("status inválido.")

    if type(payload["accepted_quantity"]) is not int or payload["accepted_quantity"] < 0:
        raise MessageValidationError("accepted_quantity tem de ser um inteiro não negativo.")

    if payload["reason"] is not None and not isinstance(payload["reason"], str):
        raise MessageValidationError("reason tem de ser uma string ou None.")

    if payload["status"] == "accepted" and payload["accepted_quantity"] <= 0:
        raise MessageValidationError("Uma resposta accepted tem de aceitar uma quantidade positiva.")

    if payload["status"] == "partially_accepted" and payload["accepted_quantity"] <= 0:
        raise MessageValidationError("Uma resposta partially_accepted tem de aceitar uma quantidade positiva.")

    if payload["status"] == "rejected" and payload["accepted_quantity"] != 0:
        raise MessageValidationError("Uma resposta rejected tem de ter accepted_quantity igual a zero.")

# Função para validar os dados específicos de um pedido de reserva de stock
def validate_stock_reservation(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma reserva de stock.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    if not payload:
        raise MessageValidationError("O payload não pode estar vazio.")

    required_fields = ["req_id", "attempt", "resource", "quantity", "destination"]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if not isinstance(payload["resource"], str) or not payload["resource"].strip():
        raise MessageValidationError("resource tem de ser uma string não vazia.")

    if type(payload["quantity"]) is not int or payload["quantity"] <= 0:
        raise MessageValidationError("quantity tem de ser um inteiro positivo.")

    if not isinstance(payload["destination"], str) or not payload["destination"].strip():
        raise MessageValidationError("destination tem de ser uma string não vazia.")

# Função para validar os dados específicos de uma resposta de reserva de stock
def validate_reservation_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta a uma reserva.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    if not payload:
        raise MessageValidationError("O payload não pode estar vazio.")

    required_fields = ["req_id", "attempt", "status", "reserved_quantity", "reason"]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if payload["status"] not in {"reserved", "rejected"}:
        raise MessageValidationError("status inválido.")

    if type(payload["reserved_quantity"]) is not int or payload["reserved_quantity"] < 0:
        raise MessageValidationError("reserved_quantity tem de ser um inteiro não negativo.")

    if payload["reason"] is not None and not isinstance(payload["reason"], str):
        raise MessageValidationError("reason tem de ser uma string ou None.")

    if payload["status"] == "reserved":
        if payload["reserved_quantity"] <= 0:
            raise MessageValidationError("Uma resposta reserved tem de reservar uma quantidade positiva.")

        if payload["reason"] is not None:
            raise MessageValidationError("Uma resposta reserved não deve ter motivo de rejeição.")

    elif payload["status"] == "rejected":
        if payload["reserved_quantity"] != 0:
            raise MessageValidationError("Uma resposta rejected tem de ter reserved_quantity igual a zero.")

        if not isinstance(payload["reason"], str) or not payload["reason"].strip():
            raise MessageValidationError("Uma resposta rejected deve indicar o motivo.")

# Função para validar os dados específicos de um pedido de transporte
def validate_transport_request(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de um pedido de transporte.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionario.")

    if not payload:
        raise MessageValidationError("O payload nao pode estar vazio.")

    required_fields = [
        "req_id",
        "attempt",
        "resource",
        "quantity",
        "origins",
        "destination"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatorio em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string nao vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")
    
    if not isinstance(payload["resource"], str) or not payload["resource"].strip():
        raise MessageValidationError("resource tem de ser uma string nao vazia.")

    if type(payload["quantity"]) is not int or payload["quantity"] <= 0:
        raise MessageValidationError("quantity tem de ser um inteiro positivo.")

    if not isinstance(payload["origins"], list) or not payload["origins"]:
        raise MessageValidationError("origins tem de ser uma lista nao vazia.")

    for origin in payload["origins"]:
        if not isinstance(origin, str) or not origin.strip():
            raise MessageValidationError("Cada origem tem de ser uma string nao vazia.")

    if not isinstance(payload["destination"], str) or not payload["destination"].strip():
        raise MessageValidationError("destination tem de ser uma string nao vazia.")

# Função para validar os dados específicos de uma resposta de transporte
def validate_transport_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta do transporte.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionario.")

    if not payload:
        raise MessageValidationError("O payload nao pode estar vazio.")

    required_fields = [
        "req_id",
        "transport_id",
        "attempt",
        "requested_quantity",
        "accepted_quantity",
        "status",
        "reason"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatorio em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string nao vazia.")

    if not isinstance(payload["transport_id"], str) or not payload["transport_id"].strip():
        raise MessageValidationError("transport_id tem de ser uma string nao vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if type(payload["requested_quantity"]) is not int or payload["requested_quantity"] <= 0:
        raise MessageValidationError("requested_quantity tem de ser um inteiro positivo.")

    if type(payload["accepted_quantity"]) is not int or payload["accepted_quantity"] < 0:
        raise MessageValidationError("accepted_quantity tem de ser um inteiro nao negativo.")

    if payload["accepted_quantity"] > payload["requested_quantity"]:
        raise MessageValidationError("A quantidade aceite nao pode ultrapassar a solicitada.")

    if payload["status"] not in {"accepted", "partially_accepted", "rejected"}:
        raise MessageValidationError("Status invalido.")

    if payload["reason"] is not None:
        if not isinstance(payload["reason"], str) or not payload["reason"].strip():
            raise MessageValidationError("reason tem de ser uma string nao vazia ou None.")

    if payload["status"] == "accepted":
        if payload["accepted_quantity"] != payload["requested_quantity"]:
            raise MessageValidationError("Uma resposta accepted tem de aceitar toda a quantidade.")

        if payload["reason"] is not None:
            raise MessageValidationError("Uma resposta accepted nao deve ter motivo de rejeicao.")

    elif payload["status"] == "partially_accepted":
        if not (0 < payload["accepted_quantity"] < payload["requested_quantity"]):
            raise MessageValidationError("Uma resposta partially_accepted tem de aceitar apenas uma parte.")

        if payload["reason"] is None:
            raise MessageValidationError("Uma resposta partially_accepted deve indicar o motivo.")

    elif payload["status"] == "rejected":
        if payload["accepted_quantity"] != 0:
            raise MessageValidationError("Uma resposta rejected tem de ter accepted_quantity igual a zero.")

        if payload["reason"] is None:
            raise MessageValidationError("Uma resposta rejected deve indicar o motivo.")

# Função para validar os dados específicos de uma autorização de entrega
def validate_delivery_authorization(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma autorização de entrega.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionario.")

    if not payload:
        raise MessageValidationError("O payload nao pode estar vazio.")

    required_fields = [
        "req_id",
        "transport_id",
        "attempt",
        "resource",
        "quantity",
        "origins",
        "source_quantities",
        "destination"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatorio em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string nao vazia.")

    if "delivery_id" in payload and (
        not isinstance(payload["delivery_id"], str) or not payload["delivery_id"].strip()
    ):
        raise MessageValidationError("delivery_id tem de ser uma string não vazia.")

    if not isinstance(payload["transport_id"], str) or not payload["transport_id"].strip():
        raise MessageValidationError("transport_id tem de ser uma string nao vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if not isinstance(payload["resource"], str) or not payload["resource"].strip():
        raise MessageValidationError("resource tem de ser uma string nao vazia.")

    if type(payload["quantity"]) is not int or payload["quantity"] <= 0:
        raise MessageValidationError("quantity tem de ser um inteiro positivo.")

    if not isinstance(payload["origins"], list) or not payload["origins"]:
        raise MessageValidationError("origins tem de ser uma lista nao vazia.")

    for origin in payload["origins"]:
        if not isinstance(origin, str) or not origin.strip():
            raise MessageValidationError("Cada origem tem de ser uma string nao vazia.")

    # Verifica se existem origens repetidas
    if len(payload["origins"]) != len(set(payload["origins"])):
        raise MessageValidationError("A lista de origens não pode conter armazéns repetidos.")

    # Verifica se source_quantities é um dicionário
    if not isinstance(payload["source_quantities"], dict) or not payload["source_quantities"]:
        raise MessageValidationError("source_quantities deve ser um dicionário nao vazio.")

    # Verifica se cada armazém tem um identificador válido
    # e uma quantidade inteira positiva
    for warehouse, quantity in payload["source_quantities"].items():
        if not isinstance(warehouse, str) or not warehouse.strip():
            raise MessageValidationError("Identificador de armazém inválido.")

        if type(quantity) is not int or quantity <= 0:
            raise MessageValidationError("Quantidade por armazém inválida.")

    # Confirma que a soma das quantidades corresponde ao total autorizado
    if sum(payload["source_quantities"].values()) != payload["quantity"]:
        raise MessageValidationError("A distribuição por armazém não corresponde à quantidade autorizada.")

    # Confirma que os armazéns indicados correspondem às origens da entrega
    if set(payload["source_quantities"].keys()) != set(payload["origins"]):
        raise MessageValidationError("As origens não correspondem aos armazéns da distribuição.")

    if not isinstance(payload["destination"], str) or not payload["destination"].strip():
        raise MessageValidationError("destination tem de ser uma string nao vazia.")


# Valida a resposta do transporte a uma autorização de entrega
def validate_delivery_authorization_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta a uma autorização de entrega.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = ["req_id", "transport_id", "attempt", "status", "reason"]
    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["req_id", "transport_id"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if payload["status"] not in {"accepted", "rejected"}:
        raise MessageValidationError("status tem de ser accepted ou rejected.")

    if payload["status"] == "accepted" and payload["reason"] is not None:
        raise MessageValidationError("Uma resposta accepted não deve indicar motivo.")

    if payload["status"] == "rejected":
        if not isinstance(payload["reason"], str) or not payload["reason"].strip():
            raise MessageValidationError("Uma resposta rejected deve indicar o motivo.")


# Função para validar os dados específicos de uma entrega concluída
def validate_delivery_completed(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma entrega concluída.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionario.")

    if not payload:
        raise MessageValidationError("O payload nao pode estar vazio.")

    # Define os campos obrigatórios de uma entrega concluída
    required_fields = [
        "delivery_id",
        "req_id",
        "transport_id",
        "attempt",
        "resource",
        "delivered_quantity",
        "source_quantities",
        "origins",
        "destination"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatorio em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string nao vazia.")

    if not isinstance(payload["delivery_id"], str) or not payload["delivery_id"].strip():
        raise MessageValidationError("delivery_id tem de ser uma string não vazia.")

    if not isinstance(payload["transport_id"], str) or not payload["transport_id"].strip():
        raise MessageValidationError("transport_id tem de ser uma string nao vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:  
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if not isinstance(payload["resource"], str) or not payload["resource"].strip():
        raise MessageValidationError("resource tem de ser uma string nao vazia.")

    if type(payload["delivered_quantity"]) is not int or payload["delivered_quantity"] <= 0:
        raise MessageValidationError("delivered_quantity tem de ser um inteiro positivo.")

    # Verifica se source_quantities é um dicionário
    if not isinstance(payload["source_quantities"], dict):
        raise MessageValidationError("source_quantities deve ser um dicionário")

    # Verifica se cada armazém tem um identificador válido
    # e uma quantidade inteira positiva
    for warehouse, quantity in payload["source_quantities"].items():
        if not isinstance(warehouse, str) or not warehouse.strip():
            raise MessageValidationError("Identificador de armazém inválido")

        if type(quantity) is not int or quantity <= 0:
            raise MessageValidationError("Quantidade por armazém inválida")

    # Confirma que a soma das quantidades corresponde ao total entregue
    if sum(payload["source_quantities"].values()) != payload["delivered_quantity"]:
        raise MessageValidationError("A distribuição por armazém não corresponde ao total entregue")

    if not isinstance(payload["origins"], list) or not payload["origins"]:
        raise MessageValidationError("origins tem de ser uma lista nao vazia.")
    
    for origin in payload["origins"]:
        if not isinstance(origin, str) or not origin.strip():
            raise MessageValidationError("Cada origem tem de ser uma string nao vazia.")

    # Verifica se existem origens repetidas
    if len(payload["origins"]) != len(set(payload["origins"])):
        raise MessageValidationError("A lista de origens não pode conter armazéns repetidos.")
    
    # Confirma que todos os armazéns indicados estão nas origens da entrega
    if set(payload["source_quantities"].keys()) != set(payload["origins"]):
        raise MessageValidationError("As origens não correspondem aos armazéns da distribuição")

    if not isinstance(payload["destination"], str) or not payload["destination"].strip():
        raise MessageValidationError("destination tem de ser uma string nao vazia.")

# Função para validar os dados específicos de atualizações de estado dos transportes
def validate_status_update(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma atualização de estado.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionario.")

    if not payload:
        raise MessageValidationError("O payload nao pode estar vazio.")

    required_fields = [
        "transport_id",
        "transport_type",
        "status",
        "current_location",
        "capacity",
        "current_load",
        "reserved_capacity",
        "available_capacity",
        "sim_time"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatorio em falta: {field}")

    if not isinstance(payload["transport_id"], str) or not payload["transport_id"].strip():
        raise MessageValidationError("transport_id tem de ser uma string nao vazia.")

    # Verifica se o tipo de transporte está definido no config
    if not isinstance(payload["transport_type"], str) or payload["transport_type"] not in TRANSPORT_TYPES:
        raise MessageValidationError("transport_type inválido.")

    # Vai buscar a capacidade definida no config
    expected_capacity = TRANSPORT_TYPES[payload["transport_type"]]["capacity"]

    if payload["status"] not in {"available", "occupied", "unavailable"}:
        raise MessageValidationError("Status invalido.")

    if not isinstance(payload["current_location"], str) or not payload["current_location"].strip():
        raise MessageValidationError("current_location tem de ser uma string nao vazia.")

    if type(payload["capacity"]) is not int:
        raise MessageValidationError("capacity tem de ser um inteiro.")

    if payload["capacity"] != expected_capacity:
        raise MessageValidationError(
            f"A capacidade de {payload['transport_type']} tem de ser "
            f"{expected_capacity}."
        )

    if (
        type(payload["reserved_capacity"]) is not int
        or payload["reserved_capacity"] < 0
    ):
        raise MessageValidationError(
            "reserved_capacity tem de ser um inteiro não negativo."
        )

    if type(payload["current_load"]) is not int or payload["current_load"] < 0:
        raise MessageValidationError("current_load tem de ser um inteiro nao negativo.")

    if payload["current_load"] > payload["capacity"]:
        raise MessageValidationError("current_load nao pode ultrapassar a capacidade.")

    if payload["current_load"] + payload["reserved_capacity"] > payload["capacity"]:
        raise MessageValidationError(
            "current_load + reserved_capacity nao pode ultrapassar a capacidade."
        )

    if type(payload["available_capacity"]) is not int or payload["available_capacity"] < 0:
        raise MessageValidationError("available_capacity tem de ser um inteiro nao negativo.")

    expected_available = (
        payload["capacity"]
        - payload["current_load"]
        - payload["reserved_capacity"]
    )

    if payload["available_capacity"] != expected_available:
        raise MessageValidationError(
            "available_capacity tem de ser igual a "
            "capacity - current_load - reserved_capacity."
        )

    if (
        type(payload["sim_time"]) not in (int, float)
        or payload["sim_time"] < 0
    ):
        raise MessageValidationError(
            "sim_time tem de ser um número não negativo."
        )

# Função para validar os dados específicos de relatórios de estradas
def validate_road_report(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de um relatório de estrada.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionario.")

    if not payload:
        raise MessageValidationError("O payload nao pode estar vazio.")

    required_fields = ["road_id", "status"]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatorio em falta: {field}")

    if not isinstance(payload["road_id"], str) or not payload["road_id"].strip():
        raise MessageValidationError("road_id tem de ser uma string nao vazia.")

    if payload["status"] not in {"clear", "blocked"}:
        raise MessageValidationError("O status da estrada tem de ser clear ou blocked.")

    # Quem descobriu o estado da estrada (opcional)
    if "source" in payload and payload["source"] not in {"scout", "truck", "ambulance"}:
        raise MessageValidationError("source tem de ser scout, truck ou ambulance.")

# Valida a confirmação de que um armazém processou um cancelamento
def validate_cancellation_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta a um cancelamento.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = ["req_id", "attempt", "status", "reason"]
    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if payload["status"] not in {"cancelled", "already_released"}:
        raise MessageValidationError("status de confirmação de cancelamento inválido.")

    if not isinstance(payload["reason"], str) or not payload["reason"].strip():
        raise MessageValidationError("reason tem de ser uma string não vazia.")


# Função para validar os dados específicos de cancelamentos
def validate_cancellation(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de um cancelamento.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    if not payload:
        raise MessageValidationError("O payload não pode estar vazio.")

    required_fields = ["req_id", "attempt", "reason"]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if not isinstance(payload["reason"], str) or not payload["reason"].strip():
        raise MessageValidationError("reason tem de ser uma string não vazia.")

    # Opcional: libertar só parte da reserva (entregas parciais)
    if "release_quantity" in payload and (
        type(payload["release_quantity"]) is not int or payload["release_quantity"] <= 0
    ):
        raise MessageValidationError("release_quantity tem de ser um inteiro positivo.")

# Função que valida uma atribuição de resgate enviada pelo DP à ambulância
def validate_rescue_assignment(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma proposta de resgate.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = [
        "rescue_id",
        "assignment_id",
        "attempt",
        "destination",
        "severity",
        "people",
        "hospital"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["rescue_id", "assignment_id", "destination"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if payload["severity"] not in {1, 2}:
        raise MessageValidationError("severity tem de ser 1 ou 2.")

    if type(payload["people"]) is not int or payload["people"] <= 0:
        raise MessageValidationError("people tem de ser um inteiro positivo.")

    if payload["severity"] == 1 and payload["hospital"] is not None:
        raise MessageValidationError(
            "Um resgate de gravidade 1 não deve indicar hospital."
        )

    if payload["severity"] == 2:
        if not isinstance(payload["hospital"], str) or not payload["hospital"].strip():
            raise MessageValidationError(
                "Um resgate de gravidade 2 tem de indicar um hospital."
            )


# Função que valida a resposta da ambulância a uma atribuição
def validate_rescue_assignment_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta a uma proposta de resgate.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = [
        "rescue_id",
        "assignment_id",
        "ambulance_id",
        "attempt",
        "status",
        "reason"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["rescue_id", "assignment_id", "ambulance_id"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    # Contract Net: "proposed" (propose, com ETA) ou "rejected" (refuse)
    if payload["status"] not in {"proposed", "rejected"}:
        raise MessageValidationError("status tem de ser proposed ou rejected.")

    if payload["status"] == "proposed":
        if payload["reason"] is not None:
            raise MessageValidationError("Uma proposta não deve indicar motivo.")
        eta = payload.get("eta_min")
        if type(eta) not in (int, float) or eta < 0:
            raise MessageValidationError("Uma proposta tem de indicar eta_min >= 0.")

    if payload["status"] == "rejected":
        if not isinstance(payload["reason"], str) or not payload["reason"].strip():
            raise MessageValidationError("Uma resposta rejected deve indicar o motivo.")


# Função que valida a adjudicação (accept/reject_proposal) de um resgate
def validate_rescue_award(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a atribuição de um resgate.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = [
        "rescue_id", "assignment_id", "ambulance_id", "attempt", "accepted",
        "severity", "people", "destination",
    ]
    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["rescue_id", "assignment_id", "ambulance_id", "destination"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if type(payload["accepted"]) is not bool:
        raise MessageValidationError("accepted tem de ser True ou False.")

    if payload["severity"] not in {1, 2}:
        raise MessageValidationError("severity tem de ser 1 ou 2.")

    if type(payload["people"]) is not int or payload["people"] <= 0:
        raise MessageValidationError("people tem de ser um inteiro positivo.")


# Função que valida a confirmação de conclusão de um resgate
def validate_rescue_completed(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de um resgate concluído.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = [
        "rescue_id",
        "assignment_id",
        "ambulance_id",
        "severity",
        "people",
        "destination",
        "result",
        "sim_time"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["rescue_id", "assignment_id", "ambulance_id", "destination"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if payload["severity"] not in {1, 2}:
        raise MessageValidationError("severity tem de ser 1 ou 2.")

    if type(payload["people"]) is not int or payload["people"] <= 0:
        raise MessageValidationError("people tem de ser um inteiro positivo.")

    expected_result = {
        1: "assistance_completed",
        2: "transport_completed"
    }

    # "mission_failed" é usado com a performativa failure, quando a
    # ambulância aceitou a missão mas não a conseguiu concluir.
    if (
        payload["result"] != expected_result[payload["severity"]]
        and payload["result"] != "mission_failed"
    ):
        raise MessageValidationError("result não corresponde à gravidade do resgate.")

    if (
        type(payload["sim_time"]) not in (int, float)
        or payload["sim_time"] < 0
    ):
        raise MessageValidationError("sim_time tem de ser um número não negativo.")

    # Opcional: minuto em que a ambulância chegou ao local (para o prazo)
    if payload.get("arrived_at") is not None and (
        type(payload["arrived_at"]) not in (int, float) or payload["arrived_at"] < 0
    ):
        raise MessageValidationError("arrived_at tem de ser um número não negativo.")


# Função que valida um pedido de cancelamento de uma atribuição de resgate
def validate_rescue_cancellation(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de o cancelamento de um resgate.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = ["rescue_id", "assignment_id", "attempt", "reason"]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["rescue_id", "assignment_id", "reason"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")


# Função que valida a atualização de estado de uma ambulância
def validate_ambulance_status_update(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a atualização de estado de uma ambulância.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = [
        "ambulance_id",
        "status",
        "current_location",
        "capacity",
        "current_load",
        "reserved_capacity",
        "available_capacity",
        "sim_time"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["ambulance_id", "current_location"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if payload["status"] not in {"available", "reserved", "occupied", "unavailable", "out_of_service"}:
        raise MessageValidationError("Status de ambulância inválido.")

    if type(payload["capacity"]) is not int or payload["capacity"] <= 0:
        raise MessageValidationError("A capacidade da ambulância tem de ser um inteiro positivo.")

    for field in ["current_load", "reserved_capacity", "available_capacity"]:
        if type(payload[field]) is not int or payload[field] < 0:
            raise MessageValidationError(f"{field} tem de ser um inteiro não negativo.")

    if payload["current_load"] + payload["reserved_capacity"] > payload["capacity"]:
        raise MessageValidationError("A carga e a capacidade reservada excedem a capacidade.")

    expected_available = (
        payload["capacity"]
        - payload["current_load"]
        - payload["reserved_capacity"]
    )

    if payload["available_capacity"] != expected_available:
        raise MessageValidationError("available_capacity tem um valor incorreto.")

    if type(payload["sim_time"]) not in (int, float) or payload["sim_time"] < 0:
        raise MessageValidationError("sim_time tem de ser um número não negativo.")
 
# Função para validar o payload de acordo com o tipo de mensagem
def validate_payload(message_type: str, payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma mensagem com o validador do seu tipo.

    Args:
        message_type (str): Tipo da mensagem.
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se o tipo for desconhecido ou o conteúdo inválido.
    """

    validators = {
        "resource_request": validate_resource_request,
        "warehouse_response": validate_warehouse_response,
        "stock_reservation": validate_stock_reservation,
        "reservation_response": validate_reservation_response,
        "cancellation_response": validate_cancellation_response,
        "transport_request": validate_transport_request,
        "transport_response": validate_transport_response,
        "delivery_authorization": validate_delivery_authorization,
        "delivery_authorization_response": validate_delivery_authorization_response,
        "delivery_completed": validate_delivery_completed,
        "status_update": validate_status_update,
        "road_report": validate_road_report,
        "cancellation": validate_cancellation,
        "pickup_completed": validate_pickup_completed,
        "rescue_assignment": validate_rescue_assignment,
        "rescue_assignment_response": validate_rescue_assignment_response,
        "rescue_award": validate_rescue_award,
        "rescue_completed": validate_rescue_completed,
        "rescue_cancellation": validate_rescue_cancellation,
        "ambulance_status_update": validate_ambulance_status_update,
        "delivery_failed": validate_delivery_failed,
        "delivery_status_request": validate_delivery_status_request,
        "delivery_status_response": validate_delivery_status_response,
        "cargo_returned": validate_cargo_returned,
        "cargo_return_response": validate_cargo_return_response,
        "stock_reservation_keepalive": validate_stock_reservation_keepalive,
        "stock_reservation_keepalive_response": validate_stock_reservation_keepalive_response,
        "pickup_rejected": validate_pickup_rejected,
        "scout_vote_request": validate_scout_vote_request,
        "scout_vote": validate_scout_vote,
        "df_register": validate_df_register,
        "df_register_response": validate_df_register_response,
        "df_search": validate_df_search,
        "df_search_response": validate_df_search_response,
    }

    validator = validators.get(message_type)

    if validator is None:
        raise MessageValidationError(
            f"Nao existe validacao para o tipo de mensagem: {message_type}"
        )

    validator(payload)

# Função para validar o aviso de que um transporte não conseguiu concluir uma entrega
def validate_delivery_failed(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma entrega falhada.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionário.")

    required_fields = [
        "req_id",
        "attempt",
        "transport_id",
        "reason",
        "loaded_quantity",
        "location"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatório em falta: {field}")

    for field in ["req_id", "transport_id", "reason", "location"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")

    if "delivery_id" in payload and (
        not isinstance(payload["delivery_id"], str) or not payload["delivery_id"].strip()
    ):
        raise MessageValidationError("delivery_id tem de ser uma string não vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if type(payload["loaded_quantity"]) is not int or payload["loaded_quantity"] < 0:
        raise MessageValidationError("loaded_quantity tem de ser um inteiro não negativo.")
    if "returned_quantity" in payload and (
        type(payload["returned_quantity"]) is not int or payload["returned_quantity"] < 0
    ):
        raise MessageValidationError("returned_quantity tem de ser um inteiro não negativo.")
    if "destination" in payload and (
        not isinstance(payload["destination"], str) or not payload["destination"].strip()
    ):
        raise MessageValidationError("destination tem de ser uma string não vazia.")
    if "accident_edge" in payload:
        edge = payload["accident_edge"]
        if not isinstance(edge, list) or len(edge) != 2 or any(not isinstance(n, str) or not n.strip() for n in edge):
            raise MessageValidationError("accident_edge tem de conter dois nós válidos.")
    if "accident_fraction" in payload:
        fraction = payload["accident_fraction"]
        if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 < fraction < 1:
            raise MessageValidationError("accident_fraction tem de estar entre 0 e 1.")

def validate_cargo_returned(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma devolução de carga.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("return_id", "req_id", "delivery_id", "attempt", "transport_id", "resource", "origin", "quantity")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Mensagem de devolução de carga incompleta.")
    for field in ("return_id", "req_id", "delivery_id", "transport_id", "resource", "origin"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")
    if type(payload["quantity"]) is not int or payload["quantity"] <= 0:
        raise MessageValidationError("quantity tem de ser um inteiro positivo.")


def validate_cargo_return_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta a uma devolução de carga.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("return_id", "req_id", "delivery_id", "attempt", "warehouse_id", "status", "quantity")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Resposta de devolução de carga incompleta.")
    for field in ("return_id", "req_id", "delivery_id", "warehouse_id"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")
    if payload["status"] not in {"returned", "already_returned", "rejected"}:
        raise MessageValidationError("Estado de devolução inválido.")
    if type(payload["quantity"]) is not int or payload["quantity"] < 0:
        raise MessageValidationError("quantity tem de ser um inteiro não negativo.")


def validate_stock_reservation_keepalive(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de o keepalive de uma reserva.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("req_id", "attempt", "destination")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Keepalive de reserva incompleto.")
    if not isinstance(payload["req_id"], str) or not payload["req_id"].strip():
        raise MessageValidationError("req_id tem de ser uma string não vazia.")
    if not isinstance(payload["destination"], str) or not payload["destination"].strip():
        raise MessageValidationError("destination tem de ser uma string não vazia.")
    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")


def validate_stock_reservation_keepalive_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta ao keepalive de uma reserva.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("req_id", "attempt", "origin", "status")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Resposta ao keepalive de reserva incompleta.")
    for field in ("req_id", "origin"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")
    if payload["status"] != "closed":
        raise MessageValidationError("Estado de keepalive inválido.")


def validate_scout_vote_request(payload: Mapping[str, Any]) -> None:
    """Pedido de votos do Scout: que estradas querem que ele vá ver.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("vote_id", "scout_id", "candidates")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Pedido de votos do scout incompleto.")
    for field in ("vote_id", "scout_id"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    candidates = payload["candidates"]
    if not isinstance(candidates, list) or not candidates:
        raise MessageValidationError("candidates tem de ser uma lista não vazia.")
    if any(not isinstance(c, str) or not c.strip() for c in candidates):
        raise MessageValidationError("Cada candidato tem de ser um road_id.")


def validate_scout_vote(payload: Mapping[str, Any]) -> None:
    """Voto para o Scout: estradas por ordem de preferência (Borda).

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    from config import SCOUT_VOTE_MAX_ROADS
    required = ("vote_id", "voter_id", "ranking")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Voto para o scout incompleto.")
    for field in ("vote_id", "voter_id"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    ranking = payload["ranking"]
    if not isinstance(ranking, list) or not 1 <= len(ranking) <= SCOUT_VOTE_MAX_ROADS:
        raise MessageValidationError(
            f"ranking tem de ter entre 1 e {SCOUT_VOTE_MAX_ROADS} estradas."
        )
    if any(not isinstance(r, str) or not r.strip() for r in ranking):
        raise MessageValidationError("Cada estrada do ranking tem de ser um road_id.")
    if len(set(ranking)) != len(ranking):
        raise MessageValidationError("O ranking não pode repetir estradas.")


def validate_pickup_rejected(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma recolha rejeitada.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("req_id", "attempt", "transport_id", "origin", "quantity", "reason")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Rejeição de recolha incompleta.")
    for field in ("req_id", "transport_id", "origin", "reason"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")
    if type(payload["quantity"]) is not int or payload["quantity"] < 0:
        raise MessageValidationError("quantity tem de ser um inteiro não negativo.")


def validate_delivery_status_request(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de um pedido de estado de entrega.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("req_id", "delivery_id", "attempt")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Pedido de estado de entrega incompleto.")
    for field in ("req_id", "delivery_id"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")


def validate_delivery_status_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta sobre o estado de uma entrega.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    required = ("req_id", "delivery_id", "attempt", "transport_id", "status", "loaded_quantity", "location")
    if not isinstance(payload, Mapping) or any(k not in payload for k in required):
        raise MessageValidationError("Resposta de estado de entrega incompleta.")
    for field in ("req_id", "delivery_id", "transport_id", "location"):
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string não vazia.")
    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")
    if payload["status"] not in {"in_progress", "completed", "failed", "unknown"}:
        raise MessageValidationError("Estado de entrega inválido.")
    if type(payload["loaded_quantity"]) is not int or payload["loaded_quantity"] < 0:
        raise MessageValidationError("loaded_quantity tem de ser um inteiro não negativo.")


# Função para validar os dados específicos de uma recolha concluída
def validate_pickup_completed(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de uma recolha concluída.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """

    if not isinstance(payload, Mapping):
        raise MessageValidationError("O payload tem de ser um dicionario.")

    if not payload:
        raise MessageValidationError("O payload nao pode estar vazio.")

    required_fields = [
        "req_id",
        "attempt",
        "transport_id",
        "resource",
        "quantity",
        "origin"
    ]

    for field in required_fields:
        if field not in payload:
            raise MessageValidationError(f"Campo obrigatorio em falta: {field}")

    for field in ["req_id", "transport_id", "resource", "origin"]:
        if not isinstance(payload[field], str) or not payload[field].strip():
            raise MessageValidationError(f"{field} tem de ser uma string nao vazia.")

    if type(payload["attempt"]) is not int or payload["attempt"] <= 0:
        raise MessageValidationError("attempt tem de ser um inteiro positivo.")

    if type(payload["quantity"]) is not int or payload["quantity"] <= 0:
        raise MessageValidationError("quantity tem de ser um inteiro positivo.")


# ---------------------------------------------------------------- páginas amarelas
DF_SERVICES = {"warehouse", "dp", "truck", "drone", "ambulance", "scout"}


def _check_df_entry(entry: Mapping[str, Any]) -> None:
    """Valida uma entrada do DF (agente, serviço e nó).

    Args:
        entry (Mapping[str, Any]): Entrada com agent_id, service e node.

    Raises:
        MessageValidationError: Se a entrada estiver incompleta ou inválida.
    """
    if not isinstance(entry, Mapping) or any(k not in entry for k in ("agent_id", "service", "node")):
        raise MessageValidationError("Registo do DF incompleto.")
    if not isinstance(entry["agent_id"], str) or not entry["agent_id"].strip():
        raise MessageValidationError("agent_id tem de ser uma string não vazia.")
    if entry["service"] not in DF_SERVICES:
        raise MessageValidationError(f"Serviço desconhecido no DF: {entry['service']}")
    if entry["node"] is not None and not isinstance(entry["node"], str):
        raise MessageValidationError("node tem de ser um nó do mapa ou null.")


def validate_df_register(payload: Mapping[str, Any]) -> None:
    """Pedido de registo no DF: quem sou, que serviço presto, onde estou.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.
    """
    _check_df_entry(payload)


def validate_df_register_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta a um registo no DF.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    if not isinstance(payload, Mapping) or any(k not in payload for k in ("agent_id", "status")):
        raise MessageValidationError("Resposta de registo do DF incompleta.")
    if payload["status"] != "registered":
        raise MessageValidationError("status do registo no DF inválido.")


def validate_df_search(payload: Mapping[str, Any]) -> None:
    """Procura no DF: que serviços se procuram.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    if not isinstance(payload, Mapping) or any(k not in payload for k in ("search_id", "services")):
        raise MessageValidationError("Procura no DF incompleta.")
    if not isinstance(payload["search_id"], str) or not payload["search_id"].strip():
        raise MessageValidationError("search_id tem de ser uma string não vazia.")
    services = payload["services"]
    if not isinstance(services, list) or not services or any(s not in DF_SERVICES for s in services):
        raise MessageValidationError("services tem de ser uma lista de serviços conhecidos.")


def validate_df_search_response(payload: Mapping[str, Any]) -> None:
    """Valida o conteúdo de a resposta a uma procura no DF.

    Args:
        payload (Mapping[str, Any]): Conteúdo (payload) da mensagem.

    Raises:
        MessageValidationError: Se faltar algum campo ou se algum valor for inválido.
    """
    if not isinstance(payload, Mapping) or any(k not in payload for k in ("search_id", "entries")):
        raise MessageValidationError("Resposta de procura do DF incompleta.")
    if not isinstance(payload["entries"], list):
        raise MessageValidationError("entries tem de ser uma lista.")
    for entry in payload["entries"]:
        _check_df_entry(entry)
