import unittest

from utils.classificacao_atividade import classificar_atividade


class ClassificacaoAtividadeTestCase(unittest.TestCase):
    def test_reconhece_voz_com_status_minusculo(self):
        self.assertEqual(
            classificar_atividade("busy", voice_status="talking"),
            ("busy", "Em Atendimento (Voz)"),
        )

    def test_reconhece_texto_pela_capacidade_ocupada(self):
        self.assertEqual(
            classificar_atividade("idle", openchannel_current_capacity=1),
            ("busy", "Em Atendimento (Texto)"),
        )

    def test_reconhece_atendimento_simultaneo(self):
        self.assertEqual(
            classificar_atividade(
                "busy",
                voice_status="Talking",
                chat_current_capacity="2",
            ),
            ("busy", "Em Atendimento (Voz + Texto)"),
        )

    def test_busy_sem_evidencia_nao_inventa_canal(self):
        self.assertEqual(
            classificar_atividade("busy"),
            ("busy", "Ocupado (Canal não identificado)"),
        )

    def test_preserva_pausa(self):
        self.assertEqual(
            classificar_atividade("pause", voice_status="talking", pause_type="LANCHE"),
            ("pause", "LANCHE"),
        )


if __name__ == "__main__":
    unittest.main()
