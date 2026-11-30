// ---------------------------------------------------------------------------
// Scout (drone de reconhecimento) - plano de decisão BDI em AgentSpeak
// Corre no SPADE com a biblioteca spade-bdi (BDIAgent).
//
// Crenças (perceções que o agente Python atualiza antes de cada decisão):
//   battery(B)              bateria que tem agora
//   voted_target(R, Need)   estrada mais votada pelos outros agentes que ainda
//                           vale a pena ver (R = número da estrada) e a bateria
//                           necessária para lá ir e chegar depois a um armazém
//   round_target(R, Need)   estrada mais próxima ainda por ver nesta volta
//   just_recharged          acabou de recarregar
//   periodic                cenário dinâmico (as estradas mudam: voltas repetidas)
//
// Desejos, por ordem de prioridade:
//   1) verificar as estradas mais votadas
//   2) inspecionar as estradas que ainda não viu
//   3) preservar a bateria (recarregar antes de um voo que não consegue fazer)
//   4) manter o mapa atualizado (nova volta) ou terminar a vistoria
//
// Intenção: a ação .intend(Acao, Estrada) escolhida, que o agente executa.
// ---------------------------------------------------------------------------

// 1) Estrada votada: vai vê-la se tiver bateria; se acabou de recarregar e
//    mesmo assim não chega, fica marcada como inalcançável; senão recarrega.
+!decide : voted_target(R, Need) & battery(B) & B >= Need
    <- .intend(inspect_voted, R).
+!decide : voted_target(R, Need) & just_recharged
    <- .intend(unreachable, R).
+!decide : voted_target(R, Need)
    <- .intend(recharge, R).

// 2) Volta normal: a estrada por ver mais próxima.
+!decide : round_target(R, Need) & battery(B) & B >= Need
    <- .intend(inspect, R).
+!decide : round_target(R, Need) & just_recharged
    <- .intend(unreachable, R).
+!decide : round_target(R, Need)
    <- .intend(recharge, R).

// 4) Nada por ver: no cenário dinâmico começa outra volta; senão termina.
+!decide : periodic
    <- .intend(new_round, none).
+!decide
    <- .intend(finish, none).
