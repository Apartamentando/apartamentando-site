/*
 * Apartamentando — Simulador Habitacional Minha Casa Minha Vida.
 *
 * Motor de regras 100% client-side. Lê o arquivo versionado
 * /data/mcmv-regras-simulador.json (faixas de renda, juros, subsídio,
 * FGTS, tetos de imóvel) e calcula enquadramento, indicações qualitativas
 * e, desde a FASE I.2, uma ESTIMATIVA MATEMÁTICA INDICATIVA de capacidade
 * de financiamento (sistemas SAC e Price), a partir de hipóteses explícitas
 * documentadas em regras.estimativa_financiamento — nunca um valor de
 * subsídio individual, a parcela final efetivamente cobrada ou uma
 * aprovação de crédito, que dependem sempre da análise da instituição
 * financeira.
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

  // Acima disso, consideramos o valor fora da capacidade segura de
  // processamento desta simulação (bem acima de qualquer cenário real de
  // financiamento habitacional) — limite deliberadamente conservador para
  // nunca chegar perto da zona onde aritmética de ponto flutuante em JS
  // perde precisão (Number.MAX_SAFE_INTEGER).
  var MAX_CENTAVOS = 10000000000; // R$ 100.000.000,00

  /**
   * Converte uma string de input (ex.: "3.500,00", "3500", "R$ 3.500,50")
   * em um inteiro de centavos. Retorna null se a entrada não for um valor
   * monetário válido: vazia, contendo letras ou qualquer caractere que não
   * seja dígito/ponto/vírgula (um "R$" inicial é tolerado), sinal de menos
   * em qualquer posição, separadores de milhar/decimal mal formados/
   * ambíguos, ou valor acima de MAX_CENTAVOS.
   */
  function parseBRLToCentavos(raw) {
    if (raw === null || raw === undefined) return null;
    var s = String(raw).trim();
    if (s === "") return null;

    // Tolera um prefixo "R$" (com ou sem espaço), mas rejeita qualquer
    // outra letra, símbolo ou sinal (inclusive "-") em qualquer posição.
    s = s.replace(/^R\$\s*/i, "").trim();
    if (s === "") return null;
    if (!/^[0-9.,]+$/.test(s)) return null;

    var integerPart, decimalDigits;
    var commaCount = (s.match(/,/g) || []).length;
    var dotCount = (s.match(/\./g) || []).length;

    if (commaCount > 1) return null; // mais de uma vírgula: formato inválido

    if (commaCount === 1) {
      var partsComma = s.split(",");
      integerPart = partsComma[0];
      decimalDigits = partsComma[1];
      if (!/^\d{1,2}$/.test(decimalDigits)) return null;
      if (integerPart === "") return null;
      if (dotCount > 0) {
        // pontos antes da vírgula só são válidos como separador de milhar,
        // em grupos de exatamente 3 dígitos (ex.: "1.234.567,00")
        if (!/^\d{1,3}(\.\d{3})*$/.test(integerPart)) return null;
        integerPart = integerPart.replace(/\./g, "");
      } else {
        if (!/^\d+$/.test(integerPart)) return null;
      }
    } else if (dotCount === 0) {
      integerPart = s;
      decimalDigits = "00";
      if (!/^\d+$/.test(integerPart)) return null;
    } else if (dotCount === 1) {
      // Um único ponto, sem vírgula: ambíguo entre separador de milhar
      // (ex.: "3.500" = R$ 3.500,00) e separador decimal (ex.: "3.5" ou
      // "3.50" = R$ 3,50). Resolvemos pela contagem de dígitos depois do
      // ponto: exatamente 3 dígitos é milhar; 1 ou 2 dígitos é decimal.
      var dotParts = s.split(".");
      if (dotParts[1].length === 3 && /^\d{1,3}$/.test(dotParts[0])) {
        integerPart = dotParts[0] + dotParts[1];
        decimalDigits = "00";
      } else if (dotParts[1].length >= 1 && dotParts[1].length <= 2 && /^\d+$/.test(dotParts[0])) {
        integerPart = dotParts[0];
        decimalDigits = dotParts[1].length === 1 ? dotParts[1] + "0" : dotParts[1];
      } else {
        return null;
      }
    } else {
      // Múltiplos pontos sem vírgula: só é válido como separador de milhar
      // bem formado (grupos de exatamente 3 dígitos).
      if (!/^\d{1,3}(\.\d{3})*$/.test(s)) return null;
      integerPart = s.replace(/\./g, "");
      decimalDigits = "00";
    }

    if (integerPart === "" || !/^\d+$/.test(integerPart)) return null;
    if (integerPart.length > 13) return null; // claramente acima da capacidade segura
    if (decimalDigits.length === 1) decimalDigits = decimalDigits + "0"; // "5" -> 50 centavos

    var value = parseInt(integerPart, 10) * 100 + parseInt(decimalDigits, 10);
    if (!isFinite(value) || !Number.isSafeInteger(value) || value < 0) return null;
    if (value > MAX_CENTAVOS) return null;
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

    var regimeVigente = regimeVigenteAgora(regras.vigencias, entrada.agora);

    return {
      dentroDoProgramaMCMV: true,
      regimeVigente: regimeVigente,
      faixa: {
        id: faixa.id,
        nome: faixa.nome,
        subsidio: faixa.subsidio,
        juros: jurosInfo,
        jurosVigente: jurosInfo ? jurosInfo[regimeVigente] : null,
        tetoImovel: faixa.teto_imovel,
        tetoImovelVigenteCentavos: faixa.teto_imovel ? faixa.teto_imovel[regimeVigente + "_centavos"] : null,
        fgtsParticipacaoCarteira: fgtsParticipacaoCarteira
      },
      fgts: {
        status: entrada.fgtsStatus,
        modalidades: regras.fgts.modalidades,
        observacaoGeral: regras.fgts.observacao_geral
      },
      vigencias: regras.vigencias,
      subsidioRegiao: regras.subsidio_regiao,
      estimativaFinanciamentoParametros: regras.estimativa_financiamento || null
    };
  }

  /* ===================== Vigência automática das regras ===================== */

  /**
   * Determina qual conjunto de regras ("atual" ou "futura") está em vigor
   * agora, comparando a data corrente no fuso horário de Brasília
   * (America/Sao_Paulo) com a data de transição publicada em
   * regras.vigencias.futura.valida_desde (ex.: "2027-01-04"). Retorna
   * "futura" a partir das 00:00 (horário de Brasília) dessa data; "atual"
   * antes disso. Função pura (recebe `agora` como parâmetro, com default
   * para o momento real) para permitir testes automatizados determinísticos.
   */
  function regimeVigenteAgora(vigencias, agora) {
    if (!vigencias || !vigencias.futura || !vigencias.futura.valida_desde) return "atual";
    var dataRef = agora || new Date();
    var dataBrasiliaStr;
    try {
      dataBrasiliaStr = new Intl.DateTimeFormat("en-CA", { timeZone: "America/Sao_Paulo", year: "numeric", month: "2-digit", day: "2-digit" }).format(dataRef);
    } catch (e) {
      // Fallback defensivo (ambiente sem suporte a timeZone do Intl): usa a
      // data UTC, que é o pior caso só poucas horas diferente de Brasília.
      dataBrasiliaStr = dataRef.toISOString().slice(0, 10);
    }
    return dataBrasiliaStr >= vigencias.futura.valida_desde ? "futura" : "atual";
  }

  /* ===================== Estimativa matemática de financiamento (FASE I.2) ===================== */

  /**
   * Converte uma taxa nominal anual (ex.: 7, significando 7% ao ano) numa
   * taxa mensal equivalente pela convenção de taxa nominal simples usada
   * nas simulações comerciais da Apartamentando para o MCMV:
   * i_mensal = taxaAnualPercentual / 1200 (equivalente a dividir a taxa
   * anual por 12 e converter de percentual para fração). Esta é uma escolha
   * metodológica explícita (ver regras.estimativa_financiamento.
   * sistemas_amortizacao.conversao_taxa_mensal), validada em 31/12/2026
   * (FASE I.2, auditoria final) contra o cenário de referência: renda de
   * R$ 4.500,00, 25% de comprometimento, prazo de 420 meses e juros
   * nominais de 7% ao ano devem produzir SAC = R$ 136.956,52 e
   * Price = R$ 176.095,92 — confirmado por teste automatizado. Não aplica
   * juros compostos nem Taxa Referencial (TR) ou qualquer outra correção.
   */
  function taxaAnualParaMensal(taxaAnualPercentual) {
    return taxaAnualPercentual / 1200;
  }

  /**
   * Estima o principal financiável pela Tabela Price (parcelas constantes),
   * dado um orçamento mensal disponível (centavos), a taxa mensal
   * equivalente (fração, não percentual) e o prazo em meses.
   * P = Orçamento x (1 - (1+i)^-n) / i ; se i === 0, P = Orçamento x n.
   */
  function principalPrice(orcamentoMensalCentavos, iMensal, nMeses) {
    if (!isFinite(orcamentoMensalCentavos) || orcamentoMensalCentavos <= 0) return 0;
    if (!isFinite(nMeses) || nMeses <= 0) return 0;
    if (iMensal <= 0) return orcamentoMensalCentavos * nMeses;
    return orcamentoMensalCentavos * (1 - Math.pow(1 + iMensal, -nMeses)) / iMensal;
  }

  /**
   * Estima o principal financiável pelo SAC (amortização constante),
   * usando a PRIMEIRA parcela do SAC (a mais alta de toda a série,
   * amortização + juros sobre o saldo devedor integral) como o teto que
   * deve caber no orçamento mensal informado:
   * Orçamento = P/n + Pxi  =>  P = Orçamento / (1/n + i).
   * Se a primeira parcela cabe no orçamento, todas as parcelas seguintes
   * (menores, por natureza do SAC) também cabem.
   */
  function principalSAC(orcamentoMensalCentavos, iMensal, nMeses) {
    if (!isFinite(orcamentoMensalCentavos) || orcamentoMensalCentavos <= 0) return 0;
    if (!isFinite(nMeses) || nMeses <= 0) return 0;
    return orcamentoMensalCentavos / (1 / nMeses + iMensal);
  }

  /**
   * Monta a estimativa completa de capacidade de financiamento (SAC e
   * Price, cotista e não cotista, quando a faixa distinguir os dois) para
   * uma faixa já resolvida por `simular()`. Função pura, sem efeitos
   * colaterais e sem tocar no DOM — facilita testes automatizados.
   *
   * entrada:
   *   rendaCentavos            — inteiro de centavos (obrigatório, > 0)
   *   percentualComprometimento — número entre 0 e 100 (ex.: 25 = 25% da renda)
   *   prazoAnos                 — inteiro > 0 (ex.: 35)
   *   jurosAtual                — objeto { cotista, nao_cotista } OU { max },
   *                               tipicamente faixaResultado.juros.atual
   *
   * saída: objeto com orçamento mensal considerado e, para cada cenário de
   * taxa disponível (cotista/não cotista OU teto único), o principal
   * estimado por SAC e por Price — sempre em centavos, sempre arredondado.
   */
  function estimarCapacidadeFinanciamento(entrada) {
    var rendaCentavos = entrada.rendaCentavos;
    var percentualComprometimento = entrada.percentualComprometimento;
    var prazoAnos = entrada.prazoAnos;
    var jurosAtual = entrada.jurosAtual;

    if (!isFinite(rendaCentavos) || rendaCentavos <= 0) return null;
    if (!isFinite(percentualComprometimento) || percentualComprometimento <= 0) return null;
    if (!isFinite(prazoAnos) || prazoAnos <= 0) return null;
    if (!jurosAtual) return null;

    var orcamentoMensalCentavos = Math.round(rendaCentavos * (percentualComprometimento / 100));
    var nMeses = Math.round(prazoAnos * 12);

    function cenario(taxaAnualPercentual) {
      if (!isFinite(taxaAnualPercentual)) return null;
      var iMensal = taxaAnualParaMensal(taxaAnualPercentual);
      return {
        taxaAnualPercentual: taxaAnualPercentual,
        taxaMensalEquivalentePercentual: iMensal * 100,
        price: { principalEstimadoCentavos: Math.round(principalPrice(orcamentoMensalCentavos, iMensal, nMeses)) },
        sac: { principalEstimadoCentavos: Math.round(principalSAC(orcamentoMensalCentavos, iMensal, nMeses)) }
      };
    }

    var cenarios = {};
    if (jurosAtual.max !== undefined) {
      cenarios.max = cenario(jurosAtual.max);
    } else {
      if (jurosAtual.nao_cotista !== undefined) cenarios.nao_cotista = cenario(jurosAtual.nao_cotista);
      if (jurosAtual.cotista !== undefined) cenarios.cotista = cenario(jurosAtual.cotista);
    }

    return {
      orcamentoMensalCentavos: orcamentoMensalCentavos,
      percentualComprometimento: percentualComprometimento,
      prazoAnos: prazoAnos,
      prazoMeses: nMeses,
      cenarios: cenarios
    };
  }

  global.ApartamentandoSimulador = {
    MAX_CENTAVOS: MAX_CENTAVOS,
    parseBRLToCentavos: parseBRLToCentavos,
    formatCentavosBRL: formatCentavosBRL,
    encontrarFaixa: encontrarFaixa,
    encontrarSubfaixaJuros: encontrarSubfaixaJuros,
    regimeVigenteAgora: regimeVigenteAgora,
    simular: simular,
    taxaAnualParaMensal: taxaAnualParaMensal,
    principalPrice: principalPrice,
    principalSAC: principalSAC,
    estimarCapacidadeFinanciamento: estimarCapacidadeFinanciamento
  };
})(typeof window !== "undefined" ? window : globalThis);
