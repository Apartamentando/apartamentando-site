/*
 * Apartamentando — Simulador Habitacional Minha Casa Minha Vida.
 *
 * Motor de regras 100% client-side. Lê o arquivo versionado
 * /data/mcmv-regras-simulador.json (faixas de renda, juros, subsídio,
 * FGTS, tetos de imóvel) e calcula apenas enquadramento e indicações
 * qualitativas — nunca um valor de subsídio individual, taxa de parcela,
 * capacidade de financiamento ou aprovação de crédito.
 *
 * Privacidade: nenhum dado financeiro informado pelo visitante (renda,
 * saldo de FGTS, valor de entrada) é enviado a terceiros, armazenado
 * automaticamente (localStorage/sessionStorage/cookies) ou incluído nos
 * parâmetros de eventos do dataLayer. Tudo roda em variáveis JS em
 * memória, descartadas ao fechar ou recarregar a página.
 *
 * Exportado como window.ApartamentandoSimulador para permitir testes
 * automatizados (ver /scripts/test_simulador_mcmv.py, que carrega este
 * arquivo num contexto Node/jsdom e chama as funções puras abaixo).
 */
(function (global) {
  "use strict";

  /* ===================== Parsing e formatação de moeda (BRL) ===================== */

  /**
   * Converte uma string de input (ex.: "3.500,00", "3500", "R$ 3.500,50")
   * em um inteiro de centavos. Retorna null se a entrada não for um valor
   * monetário válido (vazia, negativa, não numérica, etc.).
   */
  function parseBRLToCentavos(raw) {
    if (raw === null || raw === undefined) return null;
    var s = String(raw).trim();
    if (s === "") return null;
    // remove tudo que não for dígito, vírgula, ponto ou sinal de menos
    s = s.replace(/[^\d,.\-]/g, "");
    if (s === "" || s === "-") return null;
    var negative = s.indexOf("-") === 0;
    s = s.replace(/-/g, "");
    if (negative) return null; // valores financeiros não podem ser negativos nesta simulação

    // Normaliza separadores: se houver vírgula, ela é o separador decimal
    // (padrão pt-BR) e pontos são separadores de milhar.
    var hasComma = s.indexOf(",") !== -1;
    var hasDot = s.indexOf(".") !== -1;
    var normalized;
    if (hasComma) {
      normalized = s.replace(/\./g, "").replace(",", ".");
    } else if (hasDot) {
      // Sem vírgula: se houver mais de um ponto, ou um ponto seguido de
      // exatamente 3 dígitos no final (padrão de milhar, ex. "3.500"),
      // trata como separador de milhar. Caso contrário, como decimal.
      var dotParts = s.split(".");
      if (dotParts.length > 2 || (dotParts.length === 2 && dotParts[1].length === 3)) {
        normalized = s.replace(/\./g, "");
      } else {
        normalized = s;
      }
    } else {
      normalized = s;
    }

    if (!/^\d+(\.\d{1,2})?$/.test(normalized)) return null;
    var value = Math.round(parseFloat(normalized) * 100);
    if (!isFinite(value) || value < 0) return null;
    return value;
  }

  function formatCentavosBRL(centavos) {
    var value = centavos / 100;
    return value.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
  }

  /* ===================== Motor de regras ===================== */

  /**
   * Localiza a faixa de renda correspondente a `rendaCentavos` dentro de
   * `regras.faixas`. Os limites são inclusivos nas duas pontas
   * (renda_min_centavos <= renda <= renda_max_centavos).
   * Retorna o objeto da faixa, ou null se a renda ultrapassar o limite
   * geral do programa (acima de regras.fora_do_programa.renda_min_centavos).
   */
  function encontrarFaixa(regras, rendaCentavos) {
    if (rendaCentavos === null || rendaCentavos < 0) return null;
    for (var i = 0; i < regras.faixas.length; i++) {
      var f = regras.faixas[i];
      if (rendaCentavos >= f.renda_min_centavos && rendaCentavos <= f.renda_max_centavos) {
        return f;
      }
    }
    return null; // acima de R$ 13.000,00 -> fora do programa
  }

  function encontrarSubfaixaJuros(faixa, rendaCentavos) {
    if (!faixa || !faixa.juros || !faixa.juros.subfaixas) return null;
    for (var i = 0; i < faixa.juros.subfaixas.length; i++) {
      var sf = faixa.juros.subfaixas[i];
      if (rendaCentavos >= sf.renda_min_centavos && rendaCentavos <= sf.renda_max_centavos) {
        return sf;
      }
    }
    return null;
  }

  /**
   * Monta o resultado completo da simulação, de forma puramente funcional
   * (sem tocar no DOM), para facilitar testes automatizados.
   *
   * entrada:
   *   regras          — objeto já carregado de mcmv-regras-simulador.json
   *   rendaCentavos    — inteiro de centavos (obrigatório)
   *   fgtsStatus       — "informado" | "nao_sei"
   *   fgtsCentavos     — inteiro de centavos ou null (quando fgtsStatus === "informado")
   *   entradaCentavos  — inteiro de centavos (pode ser 0)
   *   regiaoId         — string, um dos ids em regras.regioes
   *
   * saída: objeto descrevendo o resultado, sem nenhum valor numérico
   * inventado (subsídio exato, parcela, taxa final, aprovação).
   */
  function simular(regras, entrada) {
    var rendaCentavos = entrada.rendaCentavos;
    var fora = rendaCentavos !== null && rendaCentavos >= regras.fora_do_programa.renda_min_centavos;

    if (fora) {
      return {
        dentroDoProgramaMCMV: false,
        mensagem: regras.fora_do_programa.observacao,
        faixa: null
      };
    }

    var faixa = encontrarFaixa(regras, rendaCentavos);
    if (!faixa) {
      return { dentroDoProgramaMCMV: false, mensagem: "Renda inválida.", faixa: null };
    }

    var subfaixaJuros = encontrarSubfaixaJuros(faixa, rendaCentavos);

    var jurosInfo = null;
    if (faixa.juros && subfaixaJuros) {
      jurosInfo = { unidade: faixa.juros.unidade, atual: subfaixaJuros.atual, futura: subfaixaJuros.futura };
    }

    var fgtsParticipacaoCarteira = null;
    if (faixa.fgts_participacao_carteira_futura) {
      for (var i = 0; i < faixa.fgts_participacao_carteira_futura.subfaixas.length; i++) {
        var sf2 = faixa.fgts_participacao_carteira_futura.subfaixas[i];
        if (rendaCentavos >= sf2.renda_min_centavos && rendaCentavos <= sf2.renda_max_centavos) {
          fgtsParticipacaoCarteira = { percentual: sf2.percentual, observacao: faixa.fgts_participacao_carteira_futura.observacao };
          break;
        }
      }
    }

    return {
      dentroDoProgramaMCMV: true,
      faixa: {
        id: faixa.id,
        nome: faixa.nome,
        subsidio: faixa.subsidio,
        juros: jurosInfo,
        tetoImovel: faixa.teto_imovel,
        fgtsParticipacaoCarteira: fgtsParticipacaoCarteira
      },
      fgts: {
        status: entrada.fgtsStatus,
        modalidades: regras.fgts.modalidades,
        observacaoGeral: regras.fgts.observacao_geral
      },
      vigencias: regras.vigencias,
      subsidioRegiao: regras.subsidio_regiao
    };
  }

  global.ApartamentandoSimulador = {
    parseBRLToCentavos: parseBRLToCentavos,
    formatCentavosBRL: formatCentavosBRL,
    encontrarFaixa: encontrarFaixa,
    encontrarSubfaixaJuros: encontrarSubfaixaJuros,
    simular: simular
  };
})(typeof window !== "undefined" ? window : globalThis);
