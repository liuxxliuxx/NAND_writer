`timescale 1ns/1ps

module tb_nand_writer;
    localparam PAGE_BYTES = 2048;

    reg clk;
    reg rstn;
    reg nand_rdy;
    wire [7:0] nand_d;
    wire nand_cle;
    wire nand_ale;
    wire nand_rd_n;
    wire nand_ce_n;
    wire nand_wr_n;
    wire nand_wp_n;
    wire [7:0] led;

    reg model_drive;
    reg [7:0] model_data;
    reg [7:0] cmd_log [0:31];
    reg [7:0] erase_addr [0:2];
    reg [7:0] prog_addr [0:4];
    integer cmd_count;
    integer erase_addr_count;
    integer prog_addr_count;
    integer prog_data_count;
    integer erase_done_count;
    integer program_done_count;
    integer status_read_count;
    integer page_data_count;
    reg erase_setup;
    reg prog_setup;
    reg prog_data_mode;
    reg status_mode;
    integer cycle;

    reg [16:0] expected_addr;
    wire [7:0] expected_data;
    wire [6:0] expected_used_pages;

    assign nand_d = model_drive ? model_data : 8'hzz;

    payload_rom u_expected_payload(
        .addr(expected_addr),
        .data(expected_data),
        .used_pages(expected_used_pages)
    );

    nand_writer_top #(
        .POWERUP_WAIT_CYCLES(4),
        .MIN_READY_WAIT_CYCLES(1),
        .RESET_TIMEOUT_CYCLES(128),
        .ERASE_TIMEOUT_CYCLES(128),
        .PROGRAM_TIMEOUT_CYCLES(128)
    ) dut(
        .FPGA_CLK_IN(clk),
        .FPGA_RSTn_IN(rstn),
        .FPGA_NAND_D(nand_d),
        .FPGA_NAND_CLE(nand_cle),
        .FPGA_NAND_ALE(nand_ale),
        .FPGA_NAND_RDY(nand_rdy),
        .FPGA_NAND_RD_N(nand_rd_n),
        .FPGA_NAND_CE_N(nand_ce_n),
        .FPGA_NAND_WR_N(nand_wr_n),
        .FPGA_NAND_WP_N(nand_wp_n),
        .FPGA_LED(led)
    );

    initial begin
        clk = 1'b0;
        forever #5 clk = ~clk;
    end

    task fail;
        input [1023:0] msg;
        begin
            $display("FAIL %0s", msg);
            $fatal(1, "%0s", msg);
        end
    endtask

    task set_busy;
        input integer clocks;
        begin
            nand_rdy = 1'b0;
            repeat (clocks) @(posedge clk);
            nand_rdy = 1'b1;
        end
    endtask

    function [7:0] expected_program_addr;
        input integer index;
        input integer page;
        begin
            case (index)
                0: expected_program_addr = 8'h00;
                1: expected_program_addr = 8'h00;
                2: expected_program_addr = page[7:0];
                3: expected_program_addr = page[15:8];
                default: expected_program_addr = 8'h00;
            endcase
        end
    endfunction

    task log_command;
        input [7:0] command;
        begin
            cmd_log[cmd_count] = command;
            cmd_count = cmd_count + 1;
            status_mode = 1'b0;
            if (command == 8'hff) begin
                erase_setup = 1'b0;
                prog_setup = 1'b0;
                prog_data_mode = 1'b0;
                set_busy(2);
            end else if (command == 8'h60) begin
                erase_setup = 1'b1;
                erase_addr_count = 0;
            end else if (command == 8'hd0) begin
                if (!erase_setup || erase_addr_count != 3) fail("erase confirm before 3 row address cycles");
                erase_done_count = erase_done_count + 1;
                erase_setup = 1'b0;
                set_busy(3);
            end else if (command == 8'h70) begin
                status_mode = 1'b1;
            end else if (command == 8'h80) begin
                if (program_done_count >= expected_used_pages) fail("program setup after all pages");
                prog_setup = 1'b1;
                prog_addr_count = 0;
                prog_data_count = 0;
            end else if (command == 8'h10) begin
                if (!prog_data_mode || prog_data_count != PAGE_BYTES) fail("program confirm before 2048 data bytes");
                program_done_count = program_done_count + 1;
                page_data_count = page_data_count + prog_data_count;
                prog_setup = 1'b0;
                prog_data_mode = 1'b0;
                set_busy(3);
            end else begin
                fail("unexpected command");
            end
        end
    endtask

    task log_address;
        input [7:0] value;
        reg [7:0] expected;
        begin
            if (erase_setup) begin
                if (erase_addr_count >= 3) fail("too many erase address cycles");
                erase_addr[erase_addr_count] = value;
                erase_addr_count = erase_addr_count + 1;
                if (value !== 8'h00) fail("erase block address should be zero");
            end else if (prog_setup) begin
                if (prog_addr_count >= 5) fail("too many program address cycles");
                prog_addr[prog_addr_count] = value;
                expected = expected_program_addr(prog_addr_count, program_done_count);
                if (value !== expected) fail("program page address mismatch");
                prog_addr_count = prog_addr_count + 1;
                if (prog_addr_count == 5) begin
                    prog_setup = 1'b0;
                    prog_data_mode = 1'b1;
                end
            end else begin
                fail("address cycle outside erase/program setup");
            end
        end
    endtask

    task log_program_data;
        input [7:0] value;
        begin
            if (!prog_data_mode) fail("program data outside program-load phase");
            if (prog_data_count >= PAGE_BYTES) fail("too many program data bytes");
            expected_addr = {program_done_count[5:0], prog_data_count[10:0]};
            #1;
            if (value !== expected_data) fail("program payload byte mismatch");
            prog_data_count = prog_data_count + 1;
        end
    endtask

    always @(posedge nand_wr_n) begin
        if (!nand_ce_n) begin
            if (nand_cle) begin
                log_command(nand_d);
            end else if (nand_ale) begin
                log_address(nand_d);
            end else begin
                log_program_data(nand_d);
            end
        end
    end

    always @(negedge nand_rd_n) begin
        if (!nand_ce_n) begin
            if (!status_mode) fail("read cycle without status command");
            model_drive = 1'b1;
            model_data = 8'h40;
            status_read_count = status_read_count + 1;
        end
    end

    always @(posedge nand_rd_n) begin
        model_drive = 1'b0;
        model_data = 8'hzz;
    end

    initial begin
        rstn = 1'b0;
        nand_rdy = 1'b1;
        model_drive = 1'b0;
        model_data = 8'hzz;
        expected_addr = 16'h0;
        cmd_count = 0;
        erase_addr_count = 0;
        prog_addr_count = 0;
        prog_data_count = 0;
        erase_done_count = 0;
        program_done_count = 0;
        status_read_count = 0;
        page_data_count = 0;
        erase_setup = 1'b0;
        prog_setup = 1'b0;
        prog_data_mode = 1'b0;
        status_mode = 1'b0;
        cycle = 0;
        repeat (12) @(posedge clk);
        rstn = 1'b1;
    end

    always @(posedge clk) begin
        cycle = cycle + 1;
        if (rstn) begin
            if (^led === 1'bx) fail("LED pins have X/Z");
            if (^{nand_cle, nand_ale, nand_rd_n, nand_ce_n, nand_wr_n, nand_wp_n} === 1'bx) fail("NAND control pins have X/Z");
            if (!nand_rd_n && dut.u_core.dq_oe) fail("core drives NAND DQ during read");
            if (model_drive && dut.u_core.dq_oe) fail("NAND DQ bus contention");
        end
        if (dut.u_core.done) begin
            if (dut.u_core.error) fail("core reported error with done");
            if (led !== 8'hc3) fail("top-level active-low done LED pattern mismatch");
            if (cmd_count != (4 + expected_used_pages * 3)) fail("unexpected command count");
            if (cmd_log[0] !== 8'hff) fail("command 0 should be reset");
            if (cmd_log[1] !== 8'h60) fail("command 1 should be erase setup");
            if (cmd_log[2] !== 8'hd0) fail("command 2 should be erase confirm");
            if (cmd_log[3] !== 8'h70) fail("command 3 should be erase status");
            if (erase_addr_count != 3) fail("erase address cycle count mismatch");
            if (erase_done_count != 1) fail("erase confirm count mismatch");
            if (program_done_count != expected_used_pages) fail("program page count mismatch");
            if (page_data_count != expected_used_pages * PAGE_BYTES) fail("program data count mismatch");
            if (status_read_count != (1 + expected_used_pages)) fail("status read count mismatch");
            $display("PASS NAND_writer multi-page burner: pages=%0d data=%0d led=%h", program_done_count, page_data_count, led);
            $finish;
        end
        if (dut.u_core.error) fail("core entered error state");
        if (cycle > 200000) fail("timeout waiting for NAND writer done");
    end
endmodule
